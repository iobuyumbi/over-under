"""Basketball backtest / threshold audit.

Replays every stored bball_results fixture through the REAL engines
(basketball_home_win.process_match, basketball_q4_under.process_match) with
team form rebuilt strictly from games BEFORE the fixture date (no lookahead),
then buckets pick probability against the actual outcome so we can see which
thresholds hit 90%+.

Usage: python _bball_audit.py
"""
import logging
from collections import defaultdict

logging.disable(logging.CRITICAL)

import basketball_data as bbdata          # noqa: E402
import basketball_home_win as BHHW        # noqa: E402
import basketball_q4_under as BQ4         # noqa: E402

DB = "basketball_results.db"

# --- disable the gates so we get the full prob -> outcome curve ------------
BHHW.BB_HW_MIN_MODEL_PROB = 0.0
BHHW.BB_HW_TIER_SOLID_CUTOFF = 0.0
BHHW.BB_HW_TIER_PREMIUM_CUTOFF = 0.99
BHHW.BB_ALLOW_WATCHLIST = True

BQ4.BB_Q4_MIN_MODEL_PROB = 0.0
BQ4.BB_Q4_LINE_MIN_MODEL_PROB = {40.0: 0.0, 43.0: 0.0}
BQ4.BB_Q4_LINE_EDGE_BUFFER = {40.0: -999.0, 43.0: -999.0}
BQ4.BB_Q4_TIER_SOLID_CUTOFF = 0.0
BQ4.BB_Q4_TIER_PREMIUM_CUTOFF = 0.99
BQ4.BB_ALLOW_WATCHLIST = True

conn = bbdata.open_results_db(DB)
raw_sql = ("select date, league, home_team, away_team, home_team_id, "
           "away_team_id, home_score, away_score, q1_home, q1_away, "
           "q2_home, q2_away, q3_home, q3_away, q4_home, q4_away "
           "from bball_results where home_score is not null "
           "and away_score is not null")
RAWS = list(conn.execute(raw_sql))

# Column order matches `_rows_to_team_perspective`.
matches = []
for (date, league, ht, at, hid, aid, hs, as_,
     q1h, q1a, q2h, q2a, q3h, q3a, q4h, q4a) in RAWS:
    matches.append({
        "date": date, "league": league, "home_team": ht, "away_team": at,
        "home_team_id": hid, "away_team_id": aid,
        "home_score": hs, "away_score": as_,
        "q1_home": q1h, "q1_away": q1a, "q2_home": q2h, "q2_away": q2a,
        "q3_home": q3h, "q3_away": q3a, "q4_home": q4h, "q4_away": q4a,
    })

# --- precomputed indexes for date-filtered form ---------------------------
_norm = bbdata._normalize_name
by_id = defaultdict(list)
by_name = defaultdict(list)
for t in RAWS:
    by_id[t[4]].append(t)
    by_id[t[5]].append(t)
    by_name[_norm(t[2])].append(t)
    by_name[_norm(t[3])].append(t)

CUTOFF = {"d": None}


def patched_team_games(conn, team_id=None, team_name=None, venue=None, limit=20):
    d = CUTOFF["d"]
    cand = []
    if team_id and team_id in by_id:
        cand += by_id[team_id]
    if team_name:
        n = _norm(team_name)
        if n in by_name:
            cand += by_name[n]
    seen = set()
    out = []
    for t in cand:
        if d is not None and (t[0] or "") >= d:
            continue
        key = (t[0], t[2], t[3])
        if key in seen:
            continue
        seen.add(key)
        out.append(t)
    out.sort(key=lambda t: t[0] or "", reverse=True)
    return bbdata._rows_to_team_perspective(out[:limit], team_id=team_id,
                                            team_name=team_name)


bbdata._team_games = patched_team_games

hw_rows = []                    # (prob, win, date)
q4_rows = defaultdict(list)     # line -> (prob, edge, win, date)
errors = judged = 0
for m in matches:
    if not bbdata.is_major_league(m.get("league", "")):
        continue
    CUTOFF["d"] = m["date"]
    card = dict(m)
    try:
        hw = BHHW.process_match(conn, card, games=10)
    except Exception:
        hw = None
        errors += 1
    if hw and hw.get("model", {}).get("home_win_prob") is not None:
        judged += 1
        hw_rows.append((hw["model"]["home_win_prob"],
                        m["home_score"] > m["away_score"], m["date"]))
    try:
        q4 = BQ4.process_match(conn, card, games=10)
    except Exception:
        q4 = []
        errors += 1
    total = bbdata.q4_total_if_valid(m)
    if total is not None:
        def u40_rate(tid, tname):
            f = bbdata.team_form(conn, tid, team_name=tname, venue=None, games=10)
            tot = [g["q4_for"] + g["q4_against"] for g in f["games"]
                   if g["q4_for"] is not None and g["q4_against"] is not None]
            return (sum(1 for x in tot if x < 40) / len(tot)) if tot else None
        hu = u40_rate(m["home_team_id"], m["home_team"])
        au = u40_rate(m["away_team_id"], m["away_team"])
        for p in q4:
            mdl = p["model"]
            q4_rows[p["line"]].append({
                "prob": mdl["under_prob"],
                "edge": p["line"] - mdl["expected_q4_total"],
                "win": total < p["line"],
                "exp": mdl["expected_q4_total"],
                "hf": mdl["home_q4_for"], "af": mdl["away_q4_for"],
                "hu": hu, "au": au,
                "league": m.get("league", ""),
                "date": m["date"],
            })

conn.close()
print("stored=%d  major-league HW judged=%d  errors=%d"
      % (len(RAWS), judged, errors))


def win(rows):
    return 100.0 * sum(1 for r in rows if r["win"]) / len(rows) if rows else 0.0


def bucket_report(title, rows, prob_key="prob", win_key="win"):
    print("\n=== %s ===" % title)
    print("all: n=%d win=%.1f%%" % (len(rows), win(rows)))
    print("%7s | %5s %7s" % ("cut>=", "n", "win%"))
    for c in (0.55, 0.60, 0.65, 0.68, 0.70, 0.72, 0.75, 0.78, 0.80, 0.85):
        sub = [r for r in rows if r[prob_key] >= c]
        if not sub:
            continue
        print("%7.2f | %5d %6.1f%%" % (c, len(sub), win(sub)))


hw = [{"prob": p, "win": w} for (p, w, _d) in hw_rows]
bucket_report("BASKETBALL HOME WIN", hw)

for line in sorted(q4_rows):
    rows = q4_rows[line]
    print("\n--- Q4 UNDER %.0f ---" % line)
    bucket_report("Q4U %.0f by prob" % line, rows)

if 40.0 in q4_rows:
    print("\n### Q4 UNDER 40 feature mining ###")
    rows = q4_rows[40.0]
    for base in (0.70, 0.75, 0.78):
        b = [r for r in rows if r["prob"] >= base]
        if not b:
            continue
        print("\n base prob>=%.2f : n=%d win=%.1f%%" % (base, len(b), win(b)))
        for label, fn in (
            ("min(hu,au)>=0.5", lambda r: (r["hu"] or 0) >= 0.5 and (r["au"] or 0) >= 0.5),
            ("min(hu,au)>=0.6", lambda r: (r["hu"] or 0) >= 0.6 and (r["au"] or 0) >= 0.6),
            ("min(hu,au)>=0.7", lambda r: (r["hu"] or 0) >= 0.7 and (r["au"] or 0) >= 0.7),
            ("avg(hu,au)>=0.6", lambda r: ((r["hu"] or 0) + (r["au"] or 0)) / 2 >= 0.6),
            ("both u40 and exp<=40", lambda r: (r["hu"] or 0) >= 0.6 and (r["au"] or 0) >= 0.6 and r["exp"] <= 40),
        ):
            sub = [r for r in b if fn(r)]
            if len(sub) >= 8:
                print("   + %-22s n=%3d win=%.1f%%" % (label, len(sub), win(sub)))

    print("\n Q4U40 prob>=0.75 by league (n>=10):")
    leagues = defaultdict(list)
    for r in rows:
        if r["prob"] >= 0.75:
            leagues[r["league"]].append(r)
    for lg, sub in sorted(leagues.items(), key=lambda kv: -win(kv[1])):
        if len(sub) >= 10:
            print("   %-34s n=%3d win=%.1f%%" % (lg[:34], len(sub), win(sub)))
