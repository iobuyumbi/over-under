"""Counterfactual: replay candidate form gates on the REAL settled Over picks.

Matches each settled overlay pick to soccer_results, rebuilds pre-match form
strictly from soccer_team_form, then reports win% for picks that PASS a gate vs
picks it would have REMOVED.
"""
import json
import re
import sqlite3
from collections import defaultdict
from datetime import datetime, timedelta

CUP_KEYWORDS = ("cup", "copa", "coupe", "trophy", "pokal", "europa",
                "conference league", "champions league", "beker", "kupa",
                "puchar", "taça", "taca")


def norm(s):
    return re.sub(r"[^a-z0-9]", "", (s or "").lower())


def load_form():
    con = sqlite3.connect("soccer_results.db")
    cur = con.cursor()
    cur.execute("SELECT match_id, date, league, home_team, away_team, "
                "home_team_id, away_team_id FROM soccer_results")
    by_key = {}
    allrows = []
    for row in cur.fetchall():
        mid, date, league, home, away, hid, aid = row
        allrows.append((date, league, home, away, hid, aid))
        by_key[(date, norm(home), norm(away))] = (hid, aid, league)
    form = defaultdict(list)
    cur.execute("SELECT team_id, date, is_home, gf, ga FROM soccer_team_form")
    for tid, date, is_home, gf, ga in cur.fetchall():
        form[tid].append((date, is_home, gf, ga))
    for k in form:
        form[k].sort(key=lambda r: r[0])
    con.close()
    return by_key, allrows, form


def rates(rows, window):
    sel = rows[:window]
    if not sel:
        return None
    n = len(sel)
    return {
        "n": n,
        "over25": sum(1 for r in sel if r[2] + r[3] >= 3) / n,
        "btts": sum(1 for r in sel if r[2] >= 1 and r[3] >= 1) / n,
        "gf": sum(r[2] for r in sel) / n,
        "ga": sum(r[3] for r in sel) / n,
        "scored": sum(1 for r in sel if r[2] >= 1) / n,
        "cs_n": sum(1 for r in sel if r[3] == 0),
    }


def feats(by_key, allrows, form, date, home, away):
    key = (date, norm(home), norm(away))
    hit = by_key.get(key)
    if not hit:
        d0 = datetime.strptime(date, "%Y-%m-%d")
        for delta in (1, -1, 2, -2, 3, -3):
            k2 = ((d0 + timedelta(days=delta)).strftime("%Y-%m-%d"),
                  norm(home), norm(away))
            if k2 in by_key:
                hit = by_key[k2]
                break
    if not hit:
        return None
    hid, aid, league = hit
    hf = [r for r in form.get(hid, []) if r[0] < date]
    af = [r for r in form.get(aid, []) if r[0] < date]
    hf.reverse(); af.reverse()
    h6, a6 = rates(hf, 6), rates(af, 6)
    h6v = rates([r for r in hf if r[1] == 1], 6)
    a6v = rates([r for r in af if r[1] == 0], 6)
    if not h6 or not a6:
        return None
    return {"h6": h6, "a6": a6, "h6v": h6v, "a6v": a6v, "league": league}


GATES = {
    "G1 away venue GF>=2.0 & both overall GA>=1.2":
        lambda f: f["a6v"] and f["a6v"]["gf"] >= 2.0 and f["h6"]["ga"] >= 1.2 and f["a6"]["ga"] >= 1.2,
    "G2 away overall btts>=0.83 & home venue GA>=1.5":
        lambda f: f["a6"]["btts"] >= 5 / 6 - 1e-9 and f["h6v"] and f["h6v"]["ga"] >= 1.5,
    "G3 both overall over25>=0.67 & home venue GF<=1.0":
        lambda f: f["h6"]["over25"] >= 4 / 6 - 1e-9 and f["a6"]["over25"] >= 4 / 6 - 1e-9 and f["h6v"] and f["h6v"]["gf"] <= 1.0,
    "G4 away venue over25>=0.83 & away overall GA<=1.0":
        lambda f: f["a6v"] and f["a6v"]["over25"] >= 5 / 6 - 1e-9 and f["a6"]["ga"] <= 1.0,
    "G5 away venue GF>=2.0 & home venue over25>=0.83":
        lambda f: f["a6v"] and f["a6v"]["gf"] >= 2.0 and f["h6v"] and f["h6v"]["over25"] >= 5 / 6 - 1e-9,
}


def main():
    by_key, allrows, form = load_form()
    with open("prediction_history.json", encoding="utf-8") as fh:
        h = json.load(fh)

    picks = [p for p in h.get("over_under", [])
             if p.get("result") in ("win", "loss") and p.get("prediction") == "over"]
    print(f"settled Over picks: {len(picks)}")

    matched = passed = 0
    totals = {"kept": [0, 0], "removed": [0, 0]}
    per_gate = {g: {"kept": [0, 0], "removed": [0, 0]} for g in GATES}
    misses = []

    for p in picks:
        f = feats(by_key, allrows, form, str(p["date"])[:10], p["home_team"], p["away_team"])
        if not f:
            misses.append(p)
            continue
        matched += 1
        win = p["result"] == "win"
        for g, fn in GATES.items():
            ok = fn(f)
            b = per_gate[g]["kept" if ok else "removed"]
            b[0] += 1
            b[1] += int(win)
        totals["kept"][0] += 1
        totals["kept"][1] += int(win)

    print(f"matched to softball_results: {matched} ({matched/len(picks)*100:.1f}%)")
    print(f"unmatched: {len(misses)}")
    if misses:
        print("  sample unmatched:", [(str(p['date']), p['home_team'], p['away_team']) for p in misses[:5]])

    print("\nBASELINE on matched set:")
    n, w = totals["kept"]
    print(f"  n={n}  win={w/n*100:.1f}%" if n else "  none")

    print("\nPER-GATE (kept = would still publish, removed = gate would drop):")
    for g, d in per_gate.items():
        kn, kw = d["kept"]
        rn, rw = d["removed"]
        kp = kw / kn * 100 if kn else 0
        rp = rw / rn * 100 if rn else 0
        print(f"  {g}")
        print(f"      kept    n={kn:>4}  win={kp:5.1f}%")
        print(f"      removed n={rn:>4}  win={rp:5.1f}%")


if __name__ == "__main__":
    main()
