#!/usr/bin/env python3
"""
BASKETBALL 4TH QUARTER UNDER PREDICTOR
=======================================
Finds "4th Quarter Under" value picks across major basketball leagues.

The market: total points scored by BOTH teams in the 4th quarter lands under
a line (default 55.5, league-adjusted).  Data: Flashscore day feed (sport 3)
for fixtures + the locally accumulated results store (basketball_results.db),
which holds per-team Q4 scoring history (q4_for / q4_against per game).

Algorithm:
  1. For each team, compute its average Q4 points scored and conceded over the
     last N games (venue-specific: home team's home games, away team's away
     games), shrunk toward the league's average Q4 total.
  2. Expected combined Q4 total = home_q4_for + away_q4_for
     (each team's offence vs the other's defence would be ideal, but we use
     each side's own Q4 scoring rate as a stable proxy; defensive Q4 rates
     feed the shrinkage baseline).
  3. Model probability that the actual Q4 total lands under the line, using a
     normal distribution around the expected total with a historical std-dev.
  4. Edge gate: expected total must sit at least BB_Q4_EDGE_BUFFER points
     below the line.
  5. Tiers (Premium / Solid / Watchlist) by model probability.
"""

import argparse
import json
import math
import statistics
import sys
from datetime import datetime, timedelta

from config import (
    BBALL_RESULTS_DB,
    BB_Q4_LINES,
    BB_Q4_MAX_SCORE,
    BB_Q4_MIN_DATA_GAMES,
    BB_Q4_MIN_MODEL_PROB,
    BB_Q4_LINE_MIN_MODEL_PROB,
    BB_Q4_LINE_MIN_HIST_U40_RATE,
    BB_Q4_TIER_PREMIUM_CUTOFF,
    BB_Q4_TIER_SOLID_CUTOFF,
    BB_Q4_EDGE_BUFFER,
    BB_Q4_LINE_EDGE_BUFFER,
    BB_ALLOW_WATCHLIST,
    BBALL_SHRINKAGE_WEIGHT,
)

import basketball_data as bbdata
from prediction_tracker import (
    record_basketball_predictions,
    write_telegram_section,
    format_compact_pick_line,
    filter_pick_items_by_dates,
)

# Historical Q4 total standard deviation (points).  Used to convert the gap
# between the expected Q4 total and the line into an under-probability via a
# normal CDF.  Empirically Q4 totals vary by ~8-9 points in the NBA.
Q4_TOTAL_STDDEV = 8.5


def _shrink(value, baseline, weight=BBALL_SHRINKAGE_WEIGHT):
    if value is None:
        return baseline
    if baseline is None:
        return value
    return value * (1.0 - weight) + baseline * weight


def _normal_cdf(x, mean, stddev):
    """Standard normal CDF via the error function."""
    if stddev <= 0:
        return 1.0 if x <= mean else 0.0
    z = (x - mean) / stddev
    return 0.5 * (1.0 + math.erf(z / math.sqrt(2.0)))


def _team_q4_scoring(conn, team_id, league, games=10, team_name=None):
    """Return (avg_q4_for, avg_q4_against, form) for a team (overall form).

    Uses overall (not venue-specific) form because the day-feed history only
    reaches ~8 days, so venue-specific samples are usually 0-1 games.

    team_name is passed alongside the id because Flashscore rotates team ids
    between days; see basketball_data._team_games.
    """
    form = bbdata.team_form(conn, team_id, team_name=team_name, venue=None,
                            games=games)
    if form["n"] == 0:
        return None, None, form
    league_ave = bbdata.league_ave(conn, league)
    league_team_q4 = (league_ave["avg_q4_total"] / 2.0
                      if league_ave["avg_q4_total"] else None)
    avg_for = _shrink(form["avg_q4_for"], league_team_q4)
    avg_against = _shrink(form["avg_q4_against"], league_team_q4)
    return avg_for, avg_against, form


def _hist_u40_rate(form, line=40.0):
    """Share of a team's recent games whose combined Q4 total landed under 40.

    Uses the same per-game q4_for/q4_against the model's averages are built
    from (games without valid quarters are already stored as None and skipped).
    Returns None when the team has no usable Q4 history.
    """
    totals = [g["q4_for"] + g["q4_against"] for g in form["games"]
              if g["q4_for"] is not None and g["q4_against"] is not None]
    if not totals:
        return None
    return sum(1 for t in totals if t < line) / len(totals)


def process_match(conn, card, games=10):
    """Evaluate one fixture against every configured Q4 line.

    Returns a list of pick dicts -- one per line the fixture clears -- because
    the same game can be a value Under at 40, 43 and 51 with different
    probabilities.  Returns [] when the fixture lacks enough data or the
    expected Q4 total cannot be estimated.
    """
    home = card["home_team"]
    away = card["away_team"]
    league = card.get("league", "")
    date_str = card.get("date") or datetime.now().strftime("%Y-%m-%d")

    home_q4_for, home_q4_against, home_form = _team_q4_scoring(
        conn, card.get("home_team_id"), league, games,
        team_name=card.get("home_team"))
    away_q4_for, away_q4_against, away_form = _team_q4_scoring(
        conn, card.get("away_team_id"), league, games,
        team_name=card.get("away_team"))

    if (home_form["n"] < BB_Q4_MIN_DATA_GAMES
            or away_form["n"] < BB_Q4_MIN_DATA_GAMES):
        return []
    if home_q4_for is None or away_q4_for is None:
        return []

    # Expected combined Q4 total.  Use a blend of each team's offence and the
    # opponent's defence: home contributes the average of (home_q4_for,
    # away_q4_against); away contributes the average of (away_q4_for,
    # home_q4_against).  This accounts for both sides of the ball.  It does not
    # depend on the line, so it is computed once and reused for every line.
    home_contrib = (home_q4_for + away_q4_against) / 2.0
    away_contrib = (away_q4_for + home_q4_against) / 2.0
    expected_total = home_contrib + away_contrib

    picks = []
    for line in BB_Q4_LINES:
        prob_under = _normal_cdf(line - 0.5, expected_total, Q4_TOTAL_STDDEV)

        # Per-line gates: each line carries its own probability floor and edge
        # buffer (the tight 40 line is the most selective); unknown lines fall
        # back to the globals.
        min_prob = BB_Q4_LINE_MIN_MODEL_PROB.get(line, BB_Q4_MIN_MODEL_PROB)
        edge_buffer = BB_Q4_LINE_EDGE_BUFFER.get(line, BB_Q4_EDGE_BUFFER)

        # The tight 40 line additionally requires BOTH teams to have a real
        # under-40 track record (see config.BB_Q4_LINE_MIN_HIST_U40_RATE).
        min_u40_rate = BB_Q4_LINE_MIN_HIST_U40_RATE.get(line)
        home_u40 = away_u40 = None
        if min_u40_rate is not None:
            home_u40 = _hist_u40_rate(home_form)
            away_u40 = _hist_u40_rate(away_form)

        score = 0
        details = {}
        checks = [
            ("edge_buffer", (line - expected_total) >= edge_buffer,
             f"expected {expected_total:.1f} is {line - expected_total:+.1f} under line {line}"),
            ("home_low_q4", home_q4_for <= (line / 2.0),
             f"home Q4 {home_q4_for:.1f} <= {line / 2.0:.1f}"),
            ("away_low_q4", away_q4_for <= (line / 2.0),
             f"away Q4 {away_q4_for:.1f} <= {line / 2.0:.1f}"),
            ("home_defence_strong", home_q4_against <= (line / 2.0),
             f"home concedes Q4 {home_q4_against:.1f} <= {line / 2.0:.1f}"),
            ("away_defence_strong", away_q4_against <= (line / 2.0),
             f"away concedes Q4 {away_q4_against:.1f} <= {line / 2.0:.1f}"),
            ("model_prob", prob_under >= min_prob,
             f"under prob {prob_under:.0%} >= {min_prob:.0%}"),
            ("not_high_pace", expected_total < line,
             f"expected {expected_total:.1f} < line {line}"),
        ]
        if min_u40_rate is not None:
            have_u40 = home_u40 is not None and away_u40 is not None
            fmt = ("both teams' Q4U40 rate >= %.0f%%" % (min_u40_rate * 100)
                   + (" (home %.0f%%, away %.0f%%)" % (home_u40 * 100, away_u40 * 100)
                      if have_u40 else " (no Q4 history)"))
            checks.append(("hist_u40_rate",
                           have_u40 and min(home_u40, away_u40) >= min_u40_rate,
                           fmt))
        for name, passed, note in checks:
            if passed:
                score += 1
            details[name] = ("OK " + note) if passed else ("FAIL " + note)

        # Hard gates: the expected total must clear the line by the edge buffer
        # (a real margin, not a coin-flip) and the model under-probability must
        # clear the line's floor.
        if (line - expected_total) < edge_buffer or prob_under < min_prob:
            continue
        # ...and, for lines that carry one, both teams must have a genuine
        # under-40 history.
        if min_u40_rate is not None and (home_u40 is None or away_u40 is None
                                         or min(home_u40, away_u40) < min_u40_rate):
            continue

        if prob_under >= BB_Q4_TIER_PREMIUM_CUTOFF:
            confidence = "perfect"
            tier = "Premium"
        elif prob_under >= BB_Q4_TIER_SOLID_CUTOFF:
            confidence = "qualified"
            tier = "Solid"
        elif BB_ALLOW_WATCHLIST:
            confidence = "close"
            tier = "Watchlist"
        else:
            # Watchlist lane dropped: a pick below the Solid cutoff is not
            # published (see config.BB_ALLOW_WATCHLIST).
            continue

        picks.append({
            "match": {
                "home_team": home,
                "away_team": away,
                "league": league,
                "date": date_str,
            },
            "home": home,
            "away": away,
            "league": league,
            "date": date_str,
            "prediction": "under",
            "line": line,
            "expected_q4_total": round(expected_total, 1),
            "prob": round(prob_under * 100, 1),
            "confidence": confidence,
            "tier": tier,
            "score": score,
            "max_score": len(checks),
            "model": {"under_prob": round(prob_under, 4),
                      "expected_q4_total": round(expected_total, 2),
                      "line": line,
                      "home_q4_for": round(home_q4_for, 2),
                      "away_q4_for": round(away_q4_for, 2)},
            "home_form": {k: home_form[k] for k in
                          ("n", "avg_q4_for", "avg_q4_against")},
            "away_form": {k: away_form[k] for k in
                          ("n", "avg_q4_for", "avg_q4_against")},
            "rule_details": details,
        })

    return picks


def collect_fixtures(dates):
    fixtures = []
    seen = set()
    for date_str in dates:
        offset = (datetime.strptime(date_str, "%Y-%m-%d").date()
                  - datetime.now().date()).days
        if offset < -bbdata.BBALL_MAX_DAYS_BACK:
            continue
        try:
            cards = bbdata.fetch_day_cards(offset)
        except Exception as exc:
            print(f"  [bball-q4] feed failed for {date_str}: {exc}")
            continue
        for c in bbdata.filter_major_leagues(cards):
            key = (c["home_team_id"], c["away_team_id"], c.get("league"))
            if not all(key[:2]) or key in seen:
                continue
            seen.add(key)
            if c.get("status") == "3":
                continue
            c = dict(c)
            c["date"] = date_str
            fixtures.append(c)
    return fixtures


def build_report(picks, scanned_dates, publish_dates):
    # A fixture can carry up to one pick per line; keep those adjacent and in
    # ascending line order so the same game's 40/43/51 rows stay together.
    picks = sorted(picks, key=lambda p: (p["home"], p["away"], p["line"]))
    premium = [p for p in picks if p["tier"] == "Premium"]
    solid = [p for p in picks if p["tier"] == "Solid"]
    watch = [p for p in picks if p["tier"] == "Watchlist"]

    def tier_block(title, items, icon):
        lines = [f"{icon} {title} ({len(items)})"]
        if not items:
            lines.append("— none")
        for p in items:
            line = (f"{p['home']} vs {p['away']} · Q4U {p['line']} "
                    f"(exp {p['expected_q4_total']}) · {p['prob']}%")
            lines.append(line)
        lines.append("")
        return lines

    free = []
    free.append(f"🏀 BASKETBALL 4TH QUARTER UNDER — {scanned_dates[0]}")
    free.append(f"Scanned: {len(scanned_dates)} day(s) · Picks: {len(picks)}")
    free.append("")
    free.extend(tier_block("Premium", premium, "🔥"))
    free.extend(tier_block("Solid", solid, "✅"))
    free.extend(tier_block("Watchlist", watch, "👀"))

    pub_picks = filter_pick_items_by_dates(picks, publish_dates)
    tg = []
    for title, items, icon in (("Premium", [p for p in pub_picks if p["tier"] == "Premium"], "🔥"),
                                ("Solid", [p for p in pub_picks if p["tier"] == "Solid"], "✅"),
                                ("Watchlist", [p for p in pub_picks if p["tier"] == "Watchlist"], "👀")):
        if not items:
            continue
        tg.append(f"{icon} {title} ({len(items)})")
        for p in items:
            tg.append(f"{p['home']} vs {p['away']} · Q4U {p['line']} · {p['prob']}%")
        tg.append("")

    detailed = list(free)
    detailed.append("── Detailed Q4 form ──")
    for p in picks:
        detailed.append("")
        detailed.append(f"  {p['home']} vs {p['away']}  ({p['league']})")
        detailed.append(f"    line {p['line']} · expected Q4 {p['expected_q4_total']} · "
                        f"prob {p['prob']}% · tier {p['tier']} · score {p['score']}/{p['max_score']}")
        detailed.append(f"    home Q4: {p['home_form']['avg_q4_for']} scored / "
                        f"{p['home_form']['avg_q4_against']} conceded (n={p['home_form']['n']})")
        detailed.append(f"    away Q4: {p['away_form']['avg_q4_for']} scored / "
                        f"{p['away_form']['avg_q4_against']} conceded (n={p['away_form']['n']})")

    return ("\n".join(free).rstrip() + "\n",
            "\n".join(tg).rstrip() + "\n",
            "\n".join(detailed).rstrip() + "\n")


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass
    parser = argparse.ArgumentParser(description="Basketball 4th Quarter Under predictor")
    parser.add_argument("date", nargs="?", default=datetime.now().strftime("%Y-%m-%d"))
    parser.add_argument("--days", type=int, default=1)
    parser.add_argument("--publish-date", default=None)
    parser.add_argument("--publish-days", type=int, default=1)
    parser.add_argument("--games", type=int, default=10)
    args = parser.parse_args()

    start = datetime.strptime(args.date, "%Y-%m-%d")
    scan_dates = [(start + timedelta(days=i)).strftime("%Y-%m-%d")
                  for i in range(args.days)]
    publish_date = args.publish_date or datetime.now().strftime("%Y-%m-%d")
    pub_start = datetime.strptime(publish_date, "%Y-%m-%d")
    publish_dates = [(pub_start + timedelta(days=i)).strftime("%Y-%m-%d")
                     for i in range(max(1, args.publish_days))]

    bbdata.collect_results(days=bbdata.BBALL_MAX_DAYS_BACK)

    fixtures = collect_fixtures(scan_dates)
    print(f"[bball-q4] {len(fixtures)} major-league fixtures to evaluate")

    picks = []
    conn = bbdata.open_results_db()
    try:
        for card in fixtures:
            picks.extend(process_match(conn, card, games=args.games))
    finally:
        conn.close()

    print(f"[bball-q4] {len(picks)} picks")

    free_report, tg_report, detailed_report = build_report(picks, scan_dates, publish_dates)

    print("\n===EMAIL_START===")
    print(free_report)
    print("===EMAIL_END===")

    write_telegram_section(tg_report, "bb_q4_telegram.txt")

    base_date = scan_dates[0]
    with open(f"basketball_q4_under_vip_report_{base_date}.txt", "w", encoding="utf-8") as f:
        f.write(detailed_report)
    with open(f"basketball_q4_under_report_{base_date}.json", "w", encoding="utf-8") as f:
        json.dump({"metadata": {"scanned_window": scan_dates,
                                "generated_at": datetime.now().isoformat()},
                   "picks": picks}, f, indent=2, default=str)

    pub_picks = filter_pick_items_by_dates(picks, publish_dates)
    record_basketball_predictions(base_date, bb_q4_under_picks=pub_picks)
    print(f"[bball-q4] recorded {len(pub_picks)} publish-window picks")


if __name__ == "__main__":
    main()
