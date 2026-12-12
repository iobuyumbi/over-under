#!/usr/bin/env python3
"""
SHOT-LUCK BACK-TEST
===================
Answers one question: does a team's *finishing over/under-performance* -- goals
scored relative to the shots it actually took -- carry any signal about how the
engine's picks settle?

The engine's own "xG" is derived from GOALS in recent form (see get_team_xg in
oo05_soccerbase.py), so it cannot tell a team that is scoring freely on few
chances apart from one creating plenty.  This script measures the gap that this
result-independent view could fill, using the shot stats accumulated forward by
collect_flashscore_stats.py.

THE SIGNAL
----------
For each team, over its last few collected matches *strictly before* the pick
date, compare goals scored with the goals its shot volume implies:

    luck = goals_for - (shots_on_target * SOT_TO_GOAL)

``luck > 0``  the team is scoring MORE than its shots justify -> due to score
              fewer goals (regression down);
``luck < 0``  the team is scoring FEWER than its shots justify -> due to score
              more (regression up).

A pick is "aligned" when its direction agrees with that regression:

    over         aligned when the fixture is due for GOALS  (luck_sum < 0)
    under        aligned when the fixture is due to slow    (luck_sum > 0)
    btts yes     aligned when the fixture is due for GOALS  (luck_sum < 0)
    btts no      aligned when the fixture is due to slow    (luck_sum > 0)
    oo05 <team>  aligned when THAT team is due to score     (team luck < 0)
    home win     aligned when home is due more than away    (home-away < 0)

If the flagged signal is real, "aligned" picks should settle better than
"misaligned" ones.  If the two win rates are the same within noise, the flag
adds nothing and should stay out of the model.

NO LEAKAGE: a pick only ever sees shot stats dated before the fixture, because
the result it settles on must never inform the signal that is being tested.

NOT ENOUGH DATA YET: the shot store only started accumulating in Dec 2026 and
the Flashscore feed reaches back ~8 days, so most of the pick history has no
preceding shot data.  Run this any time -- it reports coverage and stays silent
on the verdict until enough picks clear the sample bar.

Read-only: it opens the shot store read-only and never writes picks or results.
"""

import argparse
import json
import math
import os
import re
import sqlite3
import unicodedata

import prediction_tracker as tracker

STATS_DB = "flashscore_stats.db"

# Conversion priors used to turn shot counts into expected goals.  A shot on
# target becomes a goal a bit under a third of the time in most leagues; when a
# match serves no on-target figure we fall back to total shots at a lower rate.
SOT_TO_GOAL = 0.32
SHOT_TO_GOAL = 0.11

# How many of a team's most recent collected matches feed the luck figure, and
# how few we tolerate before calling a team's number meaningless.
DEFAULT_LOOKBACK = 10
DEFAULT_MIN_TEAM_MATCHES = 3

# Sample bars for reporting a verdict at all.
DEFAULT_MIN_TOTAL = 40   # decided picks with shot history, all markets
DEFAULT_MIN_BUCKET = 15  # decided picks in the smaller of the two buckets

# Club-type tokens that never distinguish two teams; dropped before matching.
_DROP_TOKENS = {"fc", "cf", "sc", "ac", "afc", "sk", "if", "ff", "bk", "cd", "ca", "club"}


# =============================================================================
# TEAM NAME MATCHING
# =============================================================================
def normalize_team(name):
    """Fold accents, case and punctuation so Flashscore and pick names compare."""
    text = unicodedata.normalize("NFKD", str(name or ""))
    text = "".join(ch for ch in text if not unicodedata.combining(ch))
    text = re.sub(r"[^a-z0-9 ]+", " ", text.lower())
    words = [w for w in text.split() if w and w not in _DROP_TOKENS]
    return " ".join(words)


def teams_match(a, b):
    """Loose match: equal, or one name contained in the other (min length 5)."""
    a, b = normalize_team(a), normalize_team(b)
    if not a or not b:
        return False
    if a == b:
        return True
    return len(a) >= 5 and len(b) >= 5 and (a in b or b in a)


# =============================================================================
# SHOT STORE
# =============================================================================
def _num(value):
    """Coerce a stored stat cell (int, float or numeric string) to int/None."""
    try:
        return int(float(str(value).strip().rstrip("%")))
    except (TypeError, ValueError):
        return None


def _pair(value):
    """A stat row is (home, away); normalise its shape and element types."""
    if isinstance(value, (list, tuple)) and len(value) == 2:
        return _num(value[0]), _num(value[1])
    return None, None


def load_shot_matches(db_path=STATS_DB):
    """Every stored match as a plain dict, newest fields fully parsed.

    Returns [] when the store is missing, so the script is safe to run before
    the collector has ever produced anything.
    """
    if not os.path.exists(db_path):
        return []
    conn = sqlite3.connect(f"file:{db_path}?mode=ro", uri=True)
    try:
        rows = conn.execute(
            "SELECT date, league, home_team, away_team, home_goals, away_goals,"
            " stats_json FROM match_stats"
        ).fetchall()
    finally:
        conn.close()

    matches = []
    for date, league, home, away, hg, ag, stats_json in rows:
        try:
            stats = json.loads(stats_json or "{}")
        except json.JSONDecodeError:
            stats = {}
        period = stats.get("Match") or {}
        h_shots, a_shots = _pair(period.get("Total shots"))
        h_sot, a_sot = _pair(period.get("Shots on target"))
        matches.append({
            "date": str(date or "")[:10],
            "league": league or "",
            "home_team": home or "",
            "away_team": away or "",
            "home_goals": _num(hg),
            "away_goals": _num(ag),
            "home_shots": h_shots,
            "away_shots": a_shots,
            "home_sot": h_sot,
            "away_sot": a_sot,
        })
    return matches


def expected_goals(shots, sot,
                   sot_to_goal=SOT_TO_GOAL, shot_to_goal=SHOT_TO_GOAL):
    """Expected goals from a shot profile, or None when nothing is usable."""
    if sot is not None:
        return sot * sot_to_goal
    if shots is not None:
        return shots * shot_to_goal
    return None


def build_team_index(matches):
    """Map normalised team name -> chronological list of its appearances.

    A team appears once per match it played, home or away, with goals and shot
    counts always oriented to THAT team.
    """
    index = {}
    for m in matches:
        home, away = normalize_team(m["home_team"]), normalize_team(m["away_team"])
        if home:
            index.setdefault(home, []).append({
                "date": m["date"], "gf": m["home_goals"],
                "shots": m["home_shots"], "sot": m["home_sot"],
            })
        if away:
            index.setdefault(away, []).append({
                "date": m["date"], "gf": m["away_goals"],
                "shots": m["away_shots"], "sot": m["away_sot"],
            })
    for appearances in index.values():
        appearances.sort(key=lambda x: x["date"])
    return index


def team_luck(index, team, before_date,
              lookback=DEFAULT_LOOKBACK, min_matches=DEFAULT_MIN_TEAM_MATCHES,
              sot_to_goal=SOT_TO_GOAL, shot_to_goal=SHOT_TO_GOAL):
    """Finishing luck for ``team`` as of (but not including) ``before_date``.

    Only appearances strictly before the fixture are used, so a pick can never
    be scored with hindsight.  Returns None when the team has too few usable
    matches in the window to say anything.
    """
    appearances = [
        x for x in index.get(normalize_team(team), [])
        if x["date"] < before_date
    ][-lookback:]

    goals = 0
    expected = 0.0
    used = 0
    for x in appearances:
        exp = expected_goals(x["shots"], x["sot"], sot_to_goal, shot_to_goal)
        if exp is None or x["gf"] is None:
            continue
        goals += x["gf"]
        expected += exp
        used += 1

    if used < min_matches:
        return None
    luck = goals - expected
    return {
        "matches": used,
        "goals": goals,
        "expected": round(expected, 2),
        "luck": round(luck, 2),
        "luck_pm": round(luck / used, 3),
    }


# =============================================================================
# SIGNAL
# =============================================================================
def alignment(market, prediction, home_luck, away_luck):
    """True when the pick agrees with the shot-based regression signal.

    See the module docstring for the direction of each market.  Returns None
    for a market with no defined mapping.
    """
    pred = str(prediction or "").lower()
    luck_sum = home_luck["luck_pm"] + away_luck["luck_pm"]

    if market == "over_under":
        return luck_sum < 0 if pred == "over" else luck_sum > 0
    if market == "btts":
        return luck_sum < 0 if pred == "yes" else luck_sum > 0
    if market == "oo05":
        team = home_luck if pred == "home_team_goals" else away_luck
        return team["luck_pm"] < 0
    if market == "home_win":
        return (home_luck["luck_pm"] - away_luck["luck_pm"]) < 0
    return None


def two_prop_z(wins_a, n_a, wins_b, n_b):
    """z for the difference of two proportions (a - b), or None if undefined."""
    if not n_a or not n_b:
        return None
    p_a, p_b = wins_a / n_a, wins_b / n_b
    pooled = (wins_a + wins_b) / (n_a + n_b)
    se = math.sqrt(pooled * (1 - pooled) * (1 / n_a + 1 / n_b))
    if se == 0:
        return None
    return (p_a - p_b) / se


def _pct(wins, n):
    return 100.0 * wins / n if n else 0.0


# =============================================================================
# RUN
# =============================================================================
def evaluate(history, index, lookback=DEFAULT_LOOKBACK,
             min_team_matches=DEFAULT_MIN_TEAM_MATCHES,
             sot_to_goal=SOT_TO_GOAL, shot_to_goal=SHOT_TO_GOAL):
    """Join every settled pick to its pre-match shot signal.

    Returns ``(per_market, preview)``.  ``per_market`` maps a market to aligned
    and misaligned buckets plus coverage counts; ``preview`` lists a few usable
    picks so the join can be eyeballed.
    """
    markets = ("over_under", "btts", "home_win", "oo05")
    per_market = {
        m: {"settled": 0, "usable": 0, "no_history": 0,
            "aligned": {"win": 0, "loss": 0}, "misaligned": {"win": 0, "loss": 0}}
        for m in markets
    }
    preview = []

    for market in markets:
        for pick in history.get(market, []):
            result = tracker.resolve_pick_result(pick)
            if result not in ("win", "loss"):
                continue
            bucket = per_market[market]
            bucket["settled"] += 1

            date = str(pick.get("date", ""))[:10]
            home = pick.get("home_team", pick.get("home", ""))
            away = pick.get("away_team", pick.get("away", ""))

            if not date or not home or not away:
                bucket["no_history"] += 1
                continue

            home_luck = team_luck(index, home, date, lookback, min_team_matches,
                                  sot_to_goal, shot_to_goal)
            away_luck = team_luck(index, away, date, lookback, min_team_matches,
                                  sot_to_goal, shot_to_goal)
            if home_luck is None or away_luck is None:
                bucket["no_history"] += 1
                continue

            aligned = alignment(market, pick.get("prediction"),
                                home_luck, away_luck)
            if aligned is None:
                bucket["no_history"] += 1
                continue

            bucket["usable"] += 1
            side = bucket["aligned" if aligned else "misaligned"]
            side[result] += 1

            if len(preview) < 12:
                preview.append({
                    "date": date, "market": market, "home": home, "away": away,
                    "prediction": pick.get("prediction"), "result": result,
                    "home_luck": home_luck["luck_pm"],
                    "away_luck": away_luck["luck_pm"], "aligned": aligned,
                })

    return per_market, preview


def print_report(per_market, preview, min_total, min_bucket):
    totals = {"settled": 0, "usable": 0, "no_history": 0,
              "aligned": {"win": 0, "loss": 0}, "misaligned": {"win": 0, "loss": 0}}
    print("\nSHOT-LUCK BACK-TEST")
    print("=" * 78)
    print("Does a team's finishing over/under-performance flag pick outcomes?")
    print("Held-out: each pick only sees shot stats dated BEFORE its fixture.\n")

    print(f"{'market':12s} {'settled':>8s} {'usable':>7s} {'no hist':>8s} "
          f"{'aligned':>16s} {'misaligned':>16s} {'z':>6s}")
    for market, b in per_market.items():
        for key, dest in (("settled", totals), ("usable", totals),
                          ("no_history", totals)):
            dest[key] += b[key]
        for key in ("aligned", "misaligned"):
            totals[key]["win"] += b[key]["win"]
            totals[key]["loss"] += b[key]["loss"]

        a, mi = b["aligned"], b["misaligned"]
        n_a, n_m = a["win"] + a["loss"], mi["win"] + mi["loss"]
        z = two_prop_z(a["win"], n_a, mi["win"], n_m)
        z_txt = f"{z:+.2f}" if z is not None else "-"
        print(f"{market:12s} {b['settled']:8d} {b['usable']:7d} "
              f"{b['no_history']:8d} "
              f"{_pct(a['win'], n_a):6.1f}% (n={n_a:3d}) "
              f"{_pct(mi['win'], n_m):6.1f}% (n={n_m:3d}) {z_txt:>6s}")

    a, mi = totals["aligned"], totals["misaligned"]
    n_a, n_m = a["win"] + a["loss"], mi["win"] + mi["loss"]
    z = two_prop_z(a["win"], n_a, mi["win"], n_m)
    z_txt = f"{z:+.2f}" if z is not None else "-"
    print("-" * 78)
    print(f"{'ALL':12s} {totals['settled']:8d} {totals['usable']:7d} "
          f"{totals['no_history']:8d} "
          f"{_pct(a['win'], n_a):6.1f}% (n={n_a:3d}) "
          f"{_pct(mi['win'], n_m):6.1f}% (n={n_m:3d}) {z_txt:>6s}")

    if preview:
        print("\nSample of usable picks (luck_pm: + over-performing, - due to score):")
        for p in preview:
            tag = "aligned " if p["aligned"] else "MISALIGN"
            print(f"  {p['date']} {p['market']:11s} {p['home']} vs {p['away']}"
                  f"  [{p['prediction'] or 'home win'}] {p['result']:4s}"
                  f"  h={p['home_luck']:+.2f} a={p['away_luck']:+.2f} {tag}")

    print()
    if totals["usable"] < min_total:
        short = min_total - totals["usable"]
        print(f"NOT ENOUGH DATA YET: {totals['usable']} usable picks "
              f"({min_total} needed, {short} to go).")
        print("The shot store only started accumulating in Dec 2026 and the feed")
        print("reaches back ~8 days, so coverage grows forward as matches finish.")
        print("Re-run this after more nights of collection.")
        return None

    verdict_lines = []
    for market, b in list(per_market.items()) + [("ALL", totals)]:
        a, mi = b["aligned"], b["misaligned"]
        n_a, n_m = a["win"] + a["loss"], mi["win"] + mi["loss"]
        if min(n_a, n_m) < min_bucket:
            continue
        z = two_prop_z(a["win"], n_a, mi["win"], n_m)
        if z is None:
            continue
        if abs(z) >= 2.0:
            direction = "helps" if z > 0 else "HURTS"
            verdict_lines.append(
                f"  {market}: aligned {_pct(a['win'], n_a):.1f}% vs "
                f"misaligned {_pct(mi['win'], n_m):.1f}%  (z={z:+.2f}) -> "
                f"{direction}")
        else:
            verdict_lines.append(
                f"  {market}: no separation (z={z:+.2f})")

    print(f"VERDICT (|z| >= 2.0 and both buckets >= {min_bucket} decided):")
    for line in verdict_lines or ["  no market has enough decided picks yet"]:
        print(line)
    return per_market


def main():
    parser = argparse.ArgumentParser(
        description="Back-test the shot-based finishing-luck signal on settled picks.")
    parser.add_argument("--db", default=STATS_DB, help="shot-stats SQLite store")
    parser.add_argument("--lookback", type=int, default=DEFAULT_LOOKBACK,
                        help="team matches feeding the luck figure (default 10)")
    parser.add_argument("--min-team-matches", type=int, default=DEFAULT_MIN_TEAM_MATCHES,
                        help="fewest usable team matches to trust a figure (default 3)")
    parser.add_argument("--min-total", type=int, default=DEFAULT_MIN_TOTAL,
                        help="usable picks needed before a verdict (default 40)")
    parser.add_argument("--min-bucket", type=int, default=DEFAULT_MIN_BUCKET,
                        help="decided picks needed per bucket for a verdict (default 15)")
    args = parser.parse_args()

    matches = load_shot_matches(args.db)
    if not matches:
        print(f"No shot stats in {args.db} yet -- run collect_flashscore_stats.py first.")
        return
    dates = sorted(m["date"] for m in matches if m["date"])
    print(f"Shot store: {len(matches)} matches, {dates[0]} .. {dates[-1]}")

    history = tracker.load_history()
    index = build_team_index(matches)
    per_market, preview = evaluate(
        history, index, lookback=args.lookback,
        min_team_matches=args.min_team_matches)
    print_report(per_market, preview, args.min_total, args.min_bucket)


if __name__ == "__main__":
    main()
