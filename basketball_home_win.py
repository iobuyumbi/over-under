#!/usr/bin/env python3
"""
BASKETBALL HOME WIN PREDICTOR
==============================
Finds home-win value picks across major basketball leagues.

Data: Flashscore day feed (sport 3) for fixtures + a locally accumulated
results store (basketball_results.db) for team form.  There are no draws in
basketball, so the result is binary (W/L).

Algorithm (mirrors the football Home Win engine's spirit, adapted for hoops):
  1. Strength = average point differential per game, shrunk toward the league
     mean so a thin early-season sample cannot look like an outlier.
  2. Home-court advantage is baked in by using each team's *venue-specific*
     form (home team's home games, away team's away games).
  3. A logistic model converts the (home strength - away strength) gap into a
     home-win probability.
  4. Form gate: the home side must be winning at least BB_HW_HOME_WIN_PCT_MIN
     of its recent home games, and the away side at most BB_HW_AWAY_WIN_PCT_MAX
     of its recent away games (favourite >50% vs opponent <50%).
  5. Tiers (Premium / Solid / Watchlist) by model probability.
"""

import argparse
import json
import math
import os
import sys
from datetime import datetime, timedelta

from config import (
    BBALL_RESULTS_DB,
    BB_HW_MAX_SCORE,
    BB_HW_MIN_DATA_GAMES,
    BB_HW_MIN_MODEL_PROB,
    BB_HW_MIN_STRENGTH_GAP,
    BB_HW_TIER_PREMIUM_CUTOFF,
    BB_HW_TIER_SOLID_CUTOFF,
    BB_HW_HOME_WIN_PCT_MIN,
    BB_HW_AWAY_WIN_PCT_MAX,
    BB_HW_BANKER_MIN_PROB,
    BB_ALLOW_WATCHLIST,
    BBALL_SHRINKAGE_WEIGHT,
)

import basketball_data as bbdata
from prediction_tracker import (
    record_basketball_predictions,
    record_caution_predictions,
    write_telegram_section,
    format_compact_pick_line,
    filter_pick_items_by_dates,
    is_blocked_basketball_home_win_team,
)

# A flat home-court edge (points) added to the home side's expected margin
# before converting to a win probability.  NBA home teams win ~58% of games;
# 3.0 points is a reasonable generic HCA across major leagues.
HOME_COURT_ADVANTAGE = 3.0

# One extra point of margin ≈ this much win-probability swing (logistic slope).
MARGIN_TO_PROB_SCALE = 0.055


def _shrink(value, baseline, weight=BBALL_SHRINKAGE_WEIGHT):
    """Pull `value` `weight` of the way toward `baseline` (None-safe)."""
    if value is None:
        return baseline
    if baseline is None:
        return value
    return value * (1.0 - weight) + baseline * weight


def _team_strength(conn, team_id, league, games=10, team_name=None):
    """Shrinkage-adjusted average point differential for a team (overall form).

    Uses overall (not venue-specific) form because the day-feed history only
    reaches ~8 days, so venue-specific samples are usually 0-1 games.  Home
    court advantage is applied separately via HOME_COURT_ADVANTAGE.

    team_name is passed alongside the id because Flashscore rotates team ids
    between days; see basketball_data._team_games.

    Returns (strength, form_dict) where strength is the per-game point diff
    (positive = outscores opponents) regressed toward league parity.
    """
    form = bbdata.team_form(conn, team_id, team_name=team_name, venue=None,
                            games=games)
    if form["n"] == 0:
        return None, form
    bbdata.league_ave(conn, league)
    raw_diff = form["avg_point_diff"] or 0.0
    strength = _shrink(raw_diff, 0.0)
    return strength, form


def _home_win_prob(home_strength, away_strength):
    """Logistic home-win probability from the strength gap + HCA."""
    if home_strength is None or away_strength is None:
        return None
    margin = (home_strength - away_strength) + HOME_COURT_ADVANTAGE
    return 1.0 / (1.0 + math.exp(-margin * MARGIN_TO_PROB_SCALE))


def process_match(conn, card, games=10, evaluate_blocked=False):
    """Evaluate one fixture; return a pick dict or None.

    The pick dict carries everything the report/record layer needs:
    home, away, league, date, prob, confidence tier, rule score, model,
    strength numbers, and the per-team form (for the VIP report).

    A blocked club is normally dropped at once (return None) without touching
    the database.  With ``evaluate_blocked=True`` the fixture is scored anyway
    and the returned pick carries ``"blocked": True`` so the caller can log it
    to the blocked-club (bb_caution) lane for later review, instead of
    publishing it.
    """
    home = card["home_team"]
    away = card["away_team"]
    league = card.get("league", "")
    date_str = card.get("date") or datetime.now().strftime("%Y-%m-%d")

    # Home-win club blocklist (e.g. Real Madrid): these sides are excluded from
    # basketball home-win picks regardless of how strong the model looks.
    blocked = (is_blocked_basketball_home_win_team(home)
               or is_blocked_basketball_home_win_team(away))
    if blocked and not evaluate_blocked:
        return None

    home_str, home_form = _team_strength(conn, card.get("home_team_id"),
                                         league, games,
                                         team_name=card.get("home_team"))
    away_str, away_form = _team_strength(conn, card.get("away_team_id"),
                                         league, games,
                                         team_name=card.get("away_team"))

    # Thin-data veto: both sides need at least the minimum overall games.
    if home_form["n"] < BB_HW_MIN_DATA_GAMES or away_form["n"] < BB_HW_MIN_DATA_GAMES:
        return None

    prob = _home_win_prob(home_str, away_str)
    if prob is None:
        return None

    # Rule score (out of BB_HW_MAX_SCORE).  Each check contributes a point;
    # the score is used for tiering alongside the model probability.
    score = 0
    details = {}

    home_win_pct = home_form["win_pct"] or 0.0
    away_win_pct = away_form["win_pct"] or 0.0

    checks = [
        ("home_form", home_win_pct >= BB_HW_HOME_WIN_PCT_MIN,
         f"home win% {home_win_pct:.0%} >= {BB_HW_HOME_WIN_PCT_MIN:.0%}"),
        ("away_form", away_win_pct <= BB_HW_AWAY_WIN_PCT_MAX,
         f"away win% {away_win_pct:.0%} <= {BB_HW_AWAY_WIN_PCT_MAX:.0%}"),
        ("strength_gap", (home_str - away_str) >= BB_HW_MIN_STRENGTH_GAP,
         f"str gap {home_str - away_str:+.1f} >= {BB_HW_MIN_STRENGTH_GAP}"),
        ("home_scoring", (home_form["avg_pts_for"] or 0) >= (away_form["avg_pts_against"] or 0),
         "home offence >= away defence"),
        ("away_leaky", (away_form["avg_pts_against"] or 0) >= (home_form["avg_pts_for"] or 0) * 0.85,
         "away defence leaky vs home offence"),
        ("home_defence", (home_form["avg_pts_against"] or 0) <= (away_form["avg_pts_for"] or 0) * 1.10,
         "home defence holds vs away offence"),
        ("model_prob", prob >= BB_HW_MIN_MODEL_PROB,
         f"model prob {prob:.0%} >= {BB_HW_MIN_MODEL_PROB:.0%}"),
        ("no_recent_home_slump", home_form["wins"] >= 1,
         "home side won at least one recent home game"),
    ]
    for name, passed, note in checks:
        if passed:
            score += 1
        details[name] = ("OK " + note) if passed else ("FAIL " + note)

    # Banker lane: very high model probability even if the rule score is
    # short (e.g. the favourite is dominant but the form gate is borderline).
    is_banker = prob >= BB_HW_BANKER_MIN_PROB

    if prob < BB_HW_MIN_MODEL_PROB and not is_banker:
        return None

    if prob >= BB_HW_TIER_PREMIUM_CUTOFF:
        confidence = "perfect"
        tier = "Premium"
    elif prob >= BB_HW_TIER_SOLID_CUTOFF:
        confidence = "qualified"
        tier = "Solid"
    elif BB_ALLOW_WATCHLIST:
        confidence = "close"
        tier = "Watchlist"
    else:
        # Watchlist lane dropped: a pick below the Solid cutoff is not
        # published (see config.BB_ALLOW_WATCHLIST).
        return None

    return {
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
        "prediction": "home_win",
        "prob": round(prob * 100, 1),
        "confidence": confidence,
        "tier": tier,
        "score": score,
        "max_score": len(checks),
        "is_banker": is_banker,
        "blocked": blocked,
        "model": {"home_win_prob": round(prob, 4),
                  "home_strength": round(home_str, 2),
                  "away_strength": round(away_str, 2)},
        "home_form": {k: home_form[k] for k in
                      ("n", "wins", "losses", "win_pct", "avg_pts_for",
                       "avg_pts_against", "avg_point_diff")},
        "away_form": {k: away_form[k] for k in
                      ("n", "wins", "losses", "win_pct", "avg_pts_for",
                       "avg_pts_against", "avg_point_diff")},
        "rule_details": details,
    }


def collect_fixtures(dates):
    """Gather major-league fixtures for the given date strings."""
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
            print(f"  [bball-hw] feed failed for {date_str}: {exc}")
            continue
        for c in bbdata.filter_major_leagues(cards):
            key = (c["home_team_id"], c["away_team_id"], c.get("league"))
            if not all(key[:2]) or key in seen:
                continue
            seen.add(key)
            # Only upcoming fixtures (status != 3 finished, and not already
            # scored).  A blank status usually means scheduled.
            if c.get("status") == "3":
                continue
            c = dict(c)
            c["date"] = date_str
            fixtures.append(c)
    return fixtures


def build_report(picks, scanned_dates, publish_dates):
    """Free + Telegram + detailed reports, split by tier."""
    premium = [p for p in picks if p["tier"] == "Premium"]
    solid = [p for p in picks if p["tier"] == "Solid"]
    watch = [p for p in picks if p["tier"] == "Watchlist"]
    bankers = [p for p in picks if p.get("is_banker") and p["tier"] != "Premium"]

    def tier_block(title, items, icon):
        lines = [f"{icon} {title} ({len(items)})"]
        if not items:
            lines.append("— none")
        for p in items:
            line = format_compact_pick_line(
                p["home"], p["away"], "bb_home_win", tier=p["tier"],
                prob=p["prob"], date=p["date"])
            lines.append(line)
        lines.append("")
        return lines

    # Free report
    free = []
    free.append(f"🏀 BASKETBALL HOME WIN — {scanned_dates[0]}")
    free.append(f"Scanned: {len(scanned_dates)} day(s) · Picks: {len(picks)}")
    free.append("")
    free.extend(tier_block("Premium", premium, "🔥"))
    free.extend(tier_block("Solid", solid, "✅"))
    free.extend(tier_block("Watchlist", watch, "👀"))
    if bankers:
        free.append(f"💎 Bankers (high-prob favourites, value rules short) ({len(bankers)})")
        for p in bankers:
            free.append(format_compact_pick_line(
                p["home"], p["away"], "bb_home_win", prob=p["prob"], date=p["date"]))
        free.append("")

    # Telegram section (compact, tier-grouped, publish-window only)
    pub_picks = filter_pick_items_by_dates(picks, publish_dates)
    tg = []
    for title, items, icon in (("Premium", [p for p in pub_picks if p["tier"] == "Premium"], "🔥"),
                                ("Solid", [p for p in pub_picks if p["tier"] == "Solid"], "✅"),
                                ("Watchlist", [p for p in pub_picks if p["tier"] == "Watchlist"], "👀")):
        if not items:
            continue
        tg.append(f"{icon} {title} ({len(items)})")
        for p in items:
            tg.append(format_compact_pick_line(
                p["home"], p["away"], "bb_home_win", prob=p["prob"], date=p["date"]))
        tg.append("")

    # Detailed / VIP report
    detailed = list(free)
    detailed.append("── Detailed form ──")
    for p in picks:
        detailed.append("")
        detailed.append(f"  {p['home']} vs {p['away']}  ({p['league']})")
        detailed.append(f"    prob {p['prob']}% · tier {p['tier']} · score {p['score']}/{p['max_score']}")
        hf = p["home_form"]
        af = p["away_form"]
        detailed.append(f"    home form: {hf['wins']}W-{hf['losses']}L ({hf['win_pct']:.0%}) "
                        f"diff {hf['avg_point_diff']:+.1f}  (n={hf['n']})")
        detailed.append(f"    away form: {af['wins']}W-{af['losses']}L ({af['win_pct']:.0%}) "
                        f"diff {af['avg_point_diff']:+.1f}  (n={af['n']})")
        for name, val in p["rule_details"].items():
            detailed.append(f"      {name}: {val}")

    return "\n".join(free).rstrip() + "\n", "\n".join(tg).rstrip() + "\n", "\n".join(detailed).rstrip() + "\n"


def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass
    parser = argparse.ArgumentParser(description="Basketball Home Win predictor")
    parser.add_argument("date", nargs="?", default=datetime.now().strftime("%Y-%m-%d"))
    parser.add_argument("--days", type=int, default=1)
    parser.add_argument("--publish-date", default=None)
    parser.add_argument("--publish-days", type=int, default=1)
    parser.add_argument("--games", type=int, default=10,
                        help="form games to look back (default 10)")
    args = parser.parse_args()

    start = datetime.strptime(args.date, "%Y-%m-%d")
    scan_dates = [(start + timedelta(days=i)).strftime("%Y-%m-%d")
                  for i in range(args.days)]
    publish_date = args.publish_date or datetime.now().strftime("%Y-%m-%d")
    pub_start = datetime.strptime(publish_date, "%Y-%m-%d")
    publish_dates = [(pub_start + timedelta(days=i)).strftime("%Y-%m-%d")
                     for i in range(max(1, args.publish_days))]

    # Make sure the results store is reasonably fresh before we score.
    bbdata.collect_results(days=bbdata.BBALL_MAX_DAYS_BACK)

    fixtures = collect_fixtures(scan_dates)
    print(f"[bball-hw] {len(fixtures)} major-league fixtures to evaluate")

    picks = []
    caution_picks = []
    conn = bbdata.open_results_db()
    try:
        for card in fixtures:
            is_blocked = (is_blocked_basketball_home_win_team(card["home_team"])
                          or is_blocked_basketball_home_win_team(card["away_team"]))
            pick = process_match(conn, card, games=args.games,
                                 evaluate_blocked=is_blocked)
            if not pick:
                continue
            if pick.get("blocked"):
                caution_picks.append(pick)
            else:
                picks.append(pick)
    finally:
        conn.close()

    print(f"[bball-hw] {len(picks)} picks "
          f"({len(caution_picks)} blocked-club fixtures tracked)")

    free_report, tg_report, detailed_report = build_report(picks, scan_dates, publish_dates)

    print("\n===EMAIL_START===")
    print(free_report)
    print("===EMAIL_END===")

    write_telegram_section(tg_report, "bb_hw_telegram.txt")

    base_date = scan_dates[0]
    with open(f"basketball_home_win_vip_report_{base_date}.txt", "w", encoding="utf-8") as f:
        f.write(detailed_report)
    with open(f"basketball_home_win_report_{base_date}.json", "w", encoding="utf-8") as f:
        json.dump({"metadata": {"scanned_window": scan_dates,
                                "generated_at": datetime.now().isoformat()},
                   "picks": picks}, f, indent=2, default=str)

    pub_picks = filter_pick_items_by_dates(picks, publish_dates)
    record_basketball_predictions(base_date, bb_home_win_picks=pub_picks)
    print(f"[bball-hw] recorded {len(pub_picks)} publish-window picks")

    # Blocked clubs are tracked in the SEPARATE caution store (never published),
    # so the block can be reviewed and auto-released once the club re-proves itself.
    pub_caution = filter_pick_items_by_dates(caution_picks, publish_dates)
    if pub_caution:
        record_caution_predictions(base_date, [{
            "league": p["league"], "home": p["home"], "away": p["away"],
            "date": p["date"], "confidence": p["confidence"], "prob": p["prob"],
        } for p in pub_caution], kind="bb_caution")
        print(f"[bball-hw] tracked {len(pub_caution)} blocked-club fixtures")


if __name__ == "__main__":
    main()
