"""Loss-pattern / gate research for Over 2.5, BTTS Yes, BTTS No.

Rebuilds pre-match form strictly from soccer_team_form (rows dated before the
fixture), joins the outcome from soccer_results, drops cup competitions, then
grid-searches 1-3 condition gates with a chronological holdout.
Read-only: works from a copy of the live DB to dodge any writer lock.
"""
import os
import shutil
import sqlite3
import itertools
from collections import defaultdict
from datetime import datetime

SRC = "soccer_results.db"
COPY = "_research_copy.db"

CUP_KEYWORDS = (
    "cup", "copa", "coupe", "trophy", "pokal",
    "europa", "conference league", "champions league",
    "beker", "kupa", "puchar", "taça", "taca",
    "qualification", "qualifier", "playoff", "play-off", "super cup",
)


def is_cup(league):
    low = (league or "").lower()
    return any(k in low for k in CUP_KEYWORDS)


def load():
    if os.path.exists(COPY):
        os.remove(COPY)
    shutil.copy2(SRC, COPY)
    con = sqlite3.connect(COPY)
    cur = con.cursor()

    cur.execute("SELECT match_id, date, league, home_team, away_team, "
                "home_team_id, away_team_id, home_goals, away_goals "
                "FROM soccer_results ORDER BY date")
    matches = cur.fetchall()

    form = defaultdict(list)  # team_id -> [(date, is_home, gf, ga)]
    cur.execute("SELECT team_id, date, is_home, gf, ga FROM soccer_team_form")
    for team_id, date, is_home, gf, ga in cur.fetchall():
        form[team_id].append((date, is_home, gf, ga))
    for k in form:
        form[k].sort(key=lambda r: r[0])

    con.close()
    return matches, form


def before(rows, date):
    """Form rows strictly before `date` (latest first)."""
    out = [r for r in rows if r[0] < date]
    out.reverse()
    return out


def rates(rows, window):
    """(over25_rate, btts_rate, avg_gf, avg_ga, scored_rate, cs_rate, clean_n)"""
    sel = rows[:window]
    if not sel:
        return None
    n = len(sel)
    over = sum(1 for r in sel if r[2] + r[3] >= 3)
    btts = sum(1 for r in sel if r[2] >= 1 and r[3] >= 1)
    scored = sum(1 for r in sel if r[2] >= 1)
    cs = sum(1 for r in sel if r[3] == 0)
    return {
        "n": n,
        "over25": over / n,
        "btts": btts / n,
        "gf": sum(r[2] for r in sel) / n,
        "ga": sum(r[3] for r in sel) / n,
        "scored": scored / n,
        "cs": cs / n,
        "cs_n": cs,
        "over_n": over,
        "btts_n": btts,
    }


def build():
    matches, form = load()
    rows = []
    for (mid, date, league, home, away, hid, aid, hg, ag) in matches:
        if hg is None or ag is None:
            continue
        if is_cup(league):
            continue
        hf = before(form.get(hid, []), date)
        af = before(form.get(aid, []), date)
        h6, a6 = rates(hf, 6), rates(af, 6)
        if not h6 or not a6:
            continue
        hv = [r for r in hf if r[1] == 1]
        av = [r for r in af if r[1] == 0]
        h6v, a6v = rates(hv, 6), rates(av, 6)
        rows.append({
            "date": date, "league": league, "home": home, "away": away,
            "hg": hg, "ag": ag, "total": hg + ag,
            "over25": hg + ag >= 3,
            "btts": hg >= 1 and ag >= 1,
            "h6": h6, "a6": a6, "h6v": h6v, "a6v": a6v,
        })
    return rows


# ---------------------------------------------------------------- conditions
def cond(rows):
    """name -> predicate. Each condition is a single pre-match fact."""
    c = {}
    for me in ("h6", "a6", "h6v", "a6v"):
        tag = me
        c[f"{tag}.over25>={0.83}"] = lambda r, m=me: r[m] and r[m]["over25"] >= 5 / 6 - 1e-9
        c[f"{tag}.btts>={0.83}"] = lambda r, m=me: r[m] and r[m]["btts"] >= 5 / 6 - 1e-9
        c[f"{tag}.btts<=0.17"] = lambda r, m=me: r[m] and r[m]["btts"] <= 1 / 6 + 1e-9
        c[f"{tag}.over25<=0.33"] = lambda r, m=me: r[m] and r[m]["over25"] <= 2 / 6 + 1e-9
        c[f"{tag}.gf>=2.0"] = lambda r, m=me: r[m] and r[m]["gf"] >= 2.0
        c[f"{tag}.gf<=1.0"] = lambda r, m=me: r[m] and r[m]["gf"] <= 1.0
        c[f"{tag}.ga>=1.5"] = lambda r, m=me: r[m] and r[m]["ga"] >= 1.5
        c[f"{tag}.ga<=1.0"] = lambda r, m=me: r[m] and r[m]["ga"] <= 1.0
        c[f"{tag}.scored=1.0"] = lambda r, m=me: r[m] and r[m]["scored"] >= 1.0 - 1e-9
        c[f"{tag}.cs>=3"] = lambda r, m=me: r[m] and r[m]["cs_n"] >= 3
    c["both6.over25>=0.67"] = lambda r: r["h6"]["over25"] >= 4 / 6 - 1e-9 and r["a6"]["over25"] >= 4 / 6 - 1e-9
    c["both6.btts>=0.67"] = lambda r: r["h6"]["btts"] >= 4 / 6 - 1e-9 and r["a6"]["btts"] >= 4 / 6 - 1e-9
    c["both6.ga>=1.2"] = lambda r: r["h6"]["ga"] >= 1.2 and r["a6"]["ga"] >= 1.2
    return c


def cp_low(w, n, z=1.96):
    import math
    if n == 0:
        return 0.0
    p = w / n
    d = 1 + z * z / n
    ctr = (p + z * z / (2 * n)) / d
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / d
    return (ctr - half) * 100


def rate(rows, target):
    n = len(rows)
    w = sum(1 for r in rows if r[target])
    return w, n, (w / n * 100 if n else 0.0)


def search(rows, target, min_n):
    conds = cond(rows)
    names = list(conds)
    results = []
    # 1-cond
    for k in names:
        f = conds[k]
        sel = [r for r in rows if f(r)]
        w, n, pct = rate(sel, target)
        if n >= min_n:
            results.append((pct, n, w, (k,)))
    # 2-cond
    for a, b in itertools.combinations(names, 2):
        fa, fb = conds[a], conds[b]
        sel = [r for r in rows if fa(r) and fb(r)]
        w, n, pct = rate(sel, target)
        if n >= min_n:
            results.append((pct, n, w, tuple(sorted((a, b)))))
    results.sort(key=lambda x: (-x[0], -x[1]))
    return results


def holdout(rows, combo, target):
    conds = cond(rows)
    sel = [r for r in rows if all(conds[c](r) for c in combo)]
    sel.sort(key=lambda r: r["date"])
    cut = int(len(sel) * 0.6)
    tr, te = sel[:cut], sel[cut:]
    tw, tn, _ = rate(tr, target)
    ew, en, _ = rate(te, target)
    return (tw, tn), (ew, en)


def main():
    rows = build()
    print(f"cup-free matches with form: {len(rows)}")
    base = {k: sum(1 for r in rows if r[k]) / len(rows) * 100
            for k in ("over25", "btts")}
    print(f"base rate  Over2.5={base['over25']:.1f}%  BTTSyes={base['btts']:.1f}%  "
          f"BTTSno={100-base['btts']:.1f}%")

    for target, label in (("over25", "Over 2.5"), ("btts", "BTTS Yes")):
        print("\n" + "=" * 78)
        print(f"{label}  base={base[target]:.1f}%")
        print("=" * 78)
        res = search(rows, target, 25)
        seen = set()
        shown = 0
        for pct, n, w, combo in res:
            key = tuple(combo)
            if key in seen:
                continue
            seen.add(key)
            low = cp_low(w, n)
            (tw, tn), (ew, en) = holdout(rows, combo, target)
            tr_pct = tw / tn * 100 if tn else 0
            te_pct = ew / en * 100 if en else 0
            flag = ""
            if te_pct >= base[target] + 15 and en >= 8:
                flag = "  <== STABLE"
            print(f"  {pct:5.1f}% (n={n:3}, CP-low={low:4.1f}%) train={tr_pct:5.1f}%/{tn:3} "
                  f"test={te_pct:5.1f}%/{en:3}  {' & '.join(combo)}{flag}")
            shown += 1
            if shown >= 12:
                break

    # BTTS No uses the complement target
    print("\n" + "=" * 78)
    print(f"BTTS No  base={100-base['btts']:.1f}%")
    print("=" * 78)
    for r in rows:
        r["btts_no"] = not r["btts"]
    res = search(rows, "btts_no", 25)
    shown = 0
    for pct, n, w, combo in res:
        low = cp_low(w, n)
        (tw, tn), (ew, en) = holdout(rows, combo, "btts_no")
        tr_pct = tw / tn * 100 if tn else 0
        te_pct = ew / en * 100 if en else 0
        flag = "  <== STABLE" if te_pct >= (100 - base["btts"]) + 15 and en >= 8 else ""
        print(f"  {pct:5.1f}% (n={n:3}, CP-low={low:4.1f}%) train={tr_pct:5.1f}%/{tn:3} "
              f"test={te_pct:5.1f}%/{en:3}  {' & '.join(combo)}{flag}")
        shown += 1
        if shown >= 12:
            break


if __name__ == "__main__":
    main()
