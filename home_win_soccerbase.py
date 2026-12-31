#!/usr/bin/env python3
"""
HOME WIN PREDICTOR - PRODUCTION HARDENED v5
=============================================
11-check rule system | Shrinkage strength | Logistic prob | Portfolio Kelly | SQLite Cache
"""

import json
import argparse
import sys
import math
import logging
import os
from datetime import datetime, timedelta
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor, as_completed

# ─── Centralized config (single source of truth) ──────────────────────────
from config import (
    # Shared infrastructure
    CACHE_TTL_HOURS,
    MAX_WORKERS,
    REQUEST_DELAY_MIN,
    REQUEST_DELAY_MAX,
    MAX_TOTAL_EXPOSURE,
    HOME_WIN_CACHE_DB,
    HOME_WIN_SHRINKAGE_WEIGHT,

    # Home Win scoring / tiers / weights
    MAX_HOME_WIN_SCORE,
    HW_MIN_DATA_GAMES,
    HW_WEIGHT_RULES,
    HW_WEIGHT_MODEL,
    HW_WEIGHT_EDGE,
    HW_TIER_PREMIUM_CUTOFF,
    HW_TIER_SOLID_CUTOFF,
    HW_ALLOW_WATCHLIST,
    HW_MIN_MODEL_PROB,
    HW_MIN_STRENGTH_GAP,
    HW_HALFLIFE,
    HW_BANKER_ENABLED,
    HW_BANKER_MIN_PROB,
    # Shared ">=90%" elite-lane model-probability floor
    ELITE_MIN_PROB,
    HW_ELITE_ENABLED,
    HW_ELITE_WINDOW,
    HW_ELITE_HOME_WIN_RATE,
    HW_ELITE_HOME_GA_MAX,
    HW_ELITE_AWAY_LOSS_RATE,
    HW_ELITE_MIN_GAMES,
    HW_STRONG_FAVOURITE_MIN_PROB,
    HW_STRONG_FAVOURITE_MIN_GAP,
    HW_STRONG_FAVOURITE_SCORE_TOLERANCE,

    # Home Win weak ROI / regression / H2H
    HW_WEAK_ROI_LEAGUE_KEYWORDS,
    HW_WEAK_ROI_MULTIPLIER,
    HW_CUP_COMPETITION_KEYWORDS,
    HW_DROP_CUP_COMPETITIONS,
    HW_CUP_MULTIPLIER,
    HW_REGRESSION_WIN_STREAK,
    HW_REGRESSION_PENALTY,
    HW_H2H_MIN_MEETINGS,
    HW_H2H_MAX_LOOKBACK,
    HW_H2H_AWAY_WIN_RATIO,
    HW_H2H_MIN_AWAY_WINS_FOR_ADVANTAGE,
    HW_H2H_LAST_MEETING_VETO_ENABLED,
)

# Shared scraping/caching/date/staking helpers (see utils.py) — do not
# redefine Cache, fetch, parse_date, or calculate_kelly locally; that
# copy-paste pattern is exactly what let this file and its siblings
# (over25_soccerbase.py, btts_soccerbase.py) drift apart before.
from utils import (
    Cache,
    build_session,
    fetch as _shared_fetch,
    parse_date,
    calculate_kelly as _shared_calculate_kelly,
    apply_portfolio_kelly as _shared_apply_portfolio_kelly,
    is_weak_roi_league,
    non_league_reliability_veto,
)

# Shared Soccerbase fixture/results scraping (see scraping.py). NOTE: this
# file's own get_team_form()/get_team_overall_form() below are NOT swapped
# for scraping.py's versions — they return full match dicts (this file's
# rule algorithm reads match["result"]) rather than the (gf, ga) tuples
# over25/btts use, so the shapes don't match. Only the actual HTML
# scraping (which returns dicts either way) is shared here.
from scraping import (
    fetch_soccerbase_fixtures as _shared_fetch_fixtures,
    fetch_soccerbase_team_results as _shared_fetch_team_results,
    get_h2h_meetings as _shared_get_h2h_meetings,
    _thin_count,
    _thin_total,
    world_telegram_name,
)


# Import prediction tracker
from prediction_tracker import (
    record_predictions,
    record_caution_predictions,
    format_vip_extra_lines,
    format_pick_block,
    format_compact_pick_line,
    format_confidence_label,
    describe_pick_categories,
    filter_pick_items_by_date,
    filter_pick_items_by_dates,
    is_static_blocked_fixture,
    is_home_win_team_blocked_fixture,
    write_telegram_section,
    append_yesterday_section,
    format_vip_banner,
    format_vip_summary,
    PICK_TIER_PREMIUM,
    PICK_TIER_STRONG,
    PICK_TIER_VALUE,
    COMPACT_TIER_HEADER_PREMIUM,
    COMPACT_TIER_HEADER_STRONG,
    COMPACT_TIER_HEADER_WATCH,
    MARKET_HOME_WIN,
)

# ─── Logging ──────────────────────────────────────────────────────────────
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(levelname)s - %(message)s"
)
logger = logging.getLogger(__name__)

# ─── Session + Cache (bound to this market's DB, shared TTL/concurrency) ─
session = build_session()
cache = Cache(db_path=HOME_WIN_CACHE_DB, ttl_hours=CACHE_TTL_HOURS)


def fetch(url, use_cache=True):
    """Thin wrapper binding the shared fetch() to this module's session/cache/delay config."""
    return _shared_fetch(
        url,
        session=session,
        cache=cache,
        use_cache=use_cache,
        min_delay=REQUEST_DELAY_MIN,
        max_delay=REQUEST_DELAY_MAX,
    )


# ─── Thin scraping wrappers (fine to keep here — callers below use them) ──
def fetch_soccerbase_fixtures(date_str):
    return _shared_fetch_fixtures(date_str, fetch)


def fetch_soccerbase_team_results(team_id):
    return _shared_fetch_team_results(team_id, fetch)


# =============================================================================
# FORM & DATA HELPERS
# =============================================================================
# parse_date() is imported from utils.py — do not redefine it locally.

_HW_LEAGUE_BASELINE_CACHE = {}


def get_h2h_meetings(home_team_id, away_team_id, target_date_str=None, limit=HW_H2H_MAX_LOOKBACK):
    """Recent meetings between these sides, merged from both teams' result pages."""
    return _shared_get_h2h_meetings(
        home_team_id, away_team_id, fetch_soccerbase_team_results, target_date_str, limit
    )


def _h2h_home_win_blocked(home_team_id, away_team_id, target_date_str=None):
    """Block home-win when H2H is unfavourable.

    Triggers when:
      (a) home side is winless in recent H2H with >=1 away win (bogey opponent), OR
      (b) away team has a clear H2H advantage: >=2 away wins AND away wins >= 2x home wins.
    """
    meetings = get_h2h_meetings(home_team_id, away_team_id, target_date_str)
    if not meetings:
        return False, meetings, "none"
    home_wins = sum(1 for m in meetings if m.get("result") == "W")
    away_wins = sum(1 for m in meetings if m.get("result") == "L")
    if len(meetings) >= HW_H2H_MIN_MEETINGS and home_wins == 0 and away_wins >= 1:
        return True, meetings, "home_winless"
    if len(meetings) == 1 and meetings[0].get("is_home") and meetings[0].get("result") == "L":
        return True, meetings, "single_home_loss"
    if (len(meetings) >= HW_H2H_MIN_MEETINGS
            and away_wins >= HW_H2H_MIN_AWAY_WINS_FOR_ADVANTAGE
            and away_wins >= HW_H2H_AWAY_WIN_RATIO * max(1, home_wins)):
        return True, meetings, "away_h2h_advantage"
    return False, meetings, "ok"


def _hw_h2h_last_meeting_veto(meetings):
    """Veto a home win when the most recent head-to-head went badly for the host.

    Backtest (backtest_patterns.py section 4, 455 fixtures with a recoverable
    prior meeting): the host scoring 0 in the last meeting hit just 29.6% Home
    Win, and losing it 33.2%, against a 40.2% pool baseline.  Either is a veto;
    everything else (draw / 1-goal / win) is left alone.

    ``meetings`` is the list from get_h2h_meetings (newest first), each viewed
    from the HOME team's perspective, so ``gf`` is the host's goals in that
    meeting.  Returns (blocked, reason).
    """
    if not meetings:
        return False, "no h2h"
    last = meetings[0]
    gf = last.get("gf")
    ga = last.get("ga")
    if gf is None or ga is None:
        return False, "no h2h score"
    if gf == 0:
        return True, "host blanked last meeting"
    if gf < ga:
        return True, "host lost last meeting"
    return False, "ok"


def _hw_weighted_win_rate(form, halflife=HW_HALFLIFE):
    """Exponential-decay weighted win rate.  form[0] is most recent."""
    if not form:
        return 0.5, 0.0
    w = 0.0
    w_wins = 0.0
    for idx, m in enumerate(form):
        wt = 0.5 ** (idx / halflife)
        w += wt
        if m.get("result") == "W":
            w_wins += wt
    if w <= 0:
        return 0.5, 0.0
    return w_wins / w, w


def _hw_win_streak(form):
    n = 0
    for m in form or []:
        if m.get("result") == "W":
            n += 1
        else:
            break
    return n


def _hw_regression_penalty(home_form, away_form):
    h_streak = _hw_win_streak(home_form or [])
    if h_streak >= HW_REGRESSION_WIN_STREAK:
        return 1.0 - HW_REGRESSION_PENALTY
    return 1.0


# _thin_count/_thin_total are imported from scraping.py — do not redefine locally.


def _hw_load_league_baselines():
    """Compute per-league home win rate baselines from prediction_history settled picks.

    Returns dict: league_name -> baseline_home_win_rate (0..1).
    Falls back to 0.50 for leagues with < 5 settled matches or if the history file
    is missing/invalid.
    """
    if _HW_LEAGUE_BASELINE_CACHE:
        return _HW_LEAGUE_BASELINE_CACHE
    default = 0.50
    history_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), "prediction_history.json")
    if not os.path.exists(history_path):
        _HW_LEAGUE_BASELINE_CACHE["_default"] = default
        return _HW_LEAGUE_BASELINE_CACHE
    try:
        with open(history_path, "r", encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError):
        _HW_LEAGUE_BASELINE_CACHE["_default"] = default
        return _HW_LEAGUE_BASELINE_CACHE
    league_stats = defaultdict(lambda: {"hw": 0, "n": 0})
    for row in data.get("home_win", []) or []:
        result = row.get("result")
        lg = row.get("league", "")
        if not lg:
            continue
        league_stats[lg]["n"] += 1
        if result == "win":
            league_stats[lg]["hw"] += 1
    global_hw = sum(s["hw"] for s in league_stats.values())
    global_n = max(1, sum(s["n"] for s in league_stats.values()))
    fallback = max(0.35, min(0.65, global_hw / global_n))
    _HW_LEAGUE_BASELINE_CACHE["_default"] = fallback
    for lg, s in league_stats.items():
        n = s["n"]
        if n < 5:
            _HW_LEAGUE_BASELINE_CACHE[lg] = fallback
            continue
        rate = s["hw"] / n
        _HW_LEAGUE_BASELINE_CACHE[lg] = max(0.35, min(0.65, rate))
    return _HW_LEAGUE_BASELINE_CACHE


def _hw_league_baseline(league_name):
    cache = _hw_load_league_baselines()
    return cache.get(league_name, cache.get("_default", 0.50))


def get_team_form(team_id, is_home=True, num_matches=6, target_date_str=None):
    all_matches = fetch_soccerbase_team_results(team_id)
    form = []
    target_dt = parse_date(target_date_str) if target_date_str else None

    for match in all_matches:
        match_dt = parse_date(match.get("date_str"))
        if target_dt and match_dt and match_dt >= target_dt:
            continue
        if match["is_home"] == is_home:
            form.append(match)
            if len(form) >= num_matches:
                break
    return form


def get_team_overall_form(team_id, num_matches=5, target_date_str=None):
    """Last N matches home or away combined."""
    all_matches = fetch_soccerbase_team_results(team_id)
    form = []
    target_dt = parse_date(target_date_str) if target_date_str else None

    for match in all_matches:
        match_dt = parse_date(match.get("date_str"))
        if target_dt and match_dt and match_dt >= target_dt:
            continue
        form.append(match)
        if len(form) >= num_matches:
            break
    return form


def _form_record_summary(form):
    wins = sum(1 for m in form if m["result"] == "W")
    losses = sum(1 for m in form if m["result"] == "L")
    draws = len(form) - wins - losses
    return wins, losses, draws


# =============================================================================
# HOME WIN ALGORITHM (11 Checks - Official Rules + Overall Form)
# =============================================================================
def apply_home_win_algorithm(home_data_6, away_data_6, home_overall_5=None, away_overall_5=None):
    if len(home_data_6) < HW_MIN_DATA_GAMES or len(away_data_6) < HW_MIN_DATA_GAMES:
        return None, None, {"error": "Insufficient data"}, False

    passed, failed, details = [], [], {}
    is_perfect = True

    hn = min(len(home_data_6), 6)
    an = min(len(away_data_6), 6)
    home_win = home_data_6[:hn]
    away_win = away_data_6[:an]

    # Home Checks
    home_not_lost = sum(1 for m in home_win if m["result"] != "L")
    hnl_need = _thin_count(5, 6, hn)
    if home_not_lost >= hnl_need:
        passed.append("Home form (no losses)"); details["Home form (no losses)"] = f"PASS ({home_not_lost}/{hn} No Losses >= {hnl_need})"
        if home_not_lost < hn:
            is_perfect = False
    else:
        failed.append("Home form (no losses)"); details["Home form (no losses)"] = f"FAIL ({home_not_lost}/{hn} < {hnl_need})"; is_perfect = False

    home_gf = sum(m["gf"] for m in home_win)
    hgf_need = _thin_total(10, 6, hn)
    if home_gf >= hgf_need:
        passed.append("Home goals scored"); details["Home goals scored"] = f"PASS ({home_gf} GF >= {hgf_need})"
    else:
        failed.append("Home goals scored"); details["Home goals scored"] = f"FAIL ({home_gf} < {hgf_need})"; is_perfect = False

    home_ga = sum(m["ga"] for m in home_win)
    hga_cap = _thin_total(5, 6, hn)
    if home_ga <= hga_cap:
        passed.append("Home goals conceded"); details["Home goals conceded"] = f"PASS ({home_ga} GA <= {hga_cap})"
    else:
        failed.append("Home goals conceded"); details["Home goals conceded"] = f"FAIL ({home_ga} > {hga_cap})"; is_perfect = False

    home_wins = sum(1 for m in home_win if m["result"] == "W")
    hw_need = _thin_count(3, 6, hn)
    if home_wins >= hw_need:
        passed.append("Home wins"); details["Home wins"] = f"PASS ({home_wins}/{hn} Wins >= {hw_need})"
    else:
        failed.append("Home wins"); details["Home wins"] = f"FAIL ({home_wins} < {hw_need})"; is_perfect = False

    last_n = min(2, hn)
    last_n_wins = sum(1 for m in home_win[:last_n] if m["result"] == "W")
    lr_need = max(1, round(last_n * 0.8))
    if last_n_wins >= lr_need:
        passed.append("Home recent form"); details["Home recent form"] = f"PASS (Won {last_n_wins}/{last_n} >= {lr_need})"
    else:
        failed.append("Home recent form"); details["Home recent form"] = f"FAIL ({last_n_wins}/{last_n} < {lr_need})"; is_perfect = False

    # Away Checks
    away_losses = sum(1 for m in away_win if m["result"] == "L")
    al_need = _thin_count(2, 6, an)
    if away_losses >= al_need:
        passed.append("Away losses"); details["Away losses"] = f"PASS ({away_losses}/{an} Losses >= {al_need})"
    else:
        failed.append("Away losses"); details["Away losses"] = f"FAIL ({away_losses} < {al_need})"; is_perfect = False

    away_ga = sum(m["ga"] for m in away_win)
    aga_need = _thin_total(10, 6, an)
    if away_ga >= aga_need:
        passed.append("Away goals conceded"); details["Away goals conceded"] = f"PASS ({away_ga} GA >= {aga_need})"
    else:
        failed.append("Away goals conceded"); details["Away goals conceded"] = f"FAIL ({away_ga} < {aga_need})"; is_perfect = False

    away_gf = sum(m["gf"] for m in away_win)
    agf_cap = _thin_total(5, 6, an)
    if away_gf <= agf_cap:
        passed.append("Away goals scored"); details["Away goals scored"] = f"PASS ({away_gf} GF <= {agf_cap})"
    else:
        failed.append("Away goals scored"); details["Away goals scored"] = f"FAIL ({away_gf} > {agf_cap})"; is_perfect = False

    away_wins = sum(1 for m in away_win if m["result"] == "W")
    aw_cap = _thin_count(2, 6, an)
    if away_wins <= aw_cap:
        passed.append("Away wins"); details["Away wins"] = f"PASS ({away_wins}/{an} Wins <= {aw_cap})"
    else:
        failed.append("Away wins"); details["Away wins"] = f"FAIL ({away_wins} > {aw_cap})"; is_perfect = False

    # Overall form (last 5, home or away combined) — thin-data fallback for 2+ matches
    home_overall_5 = home_overall_5 or []
    ho_n = min(len(home_overall_5), 5)
    if ho_n >= 5:
        hw, hl, _ = _form_record_summary(home_overall_5[:5])
        home_overall_ok = hl <= 1 or (hl == 2 and hw == 3)
        if home_overall_ok:
            passed.append("Home overall form (5)")
            details["Home overall form (5)"] = f"PASS ({hw}W-{hl}L in 5)"
            if hl == 2:
                is_perfect = False
        else:
            failed.append("Home overall form (5)")
            details["Home overall form (5)"] = f"FAIL ({hw}W-{hl}L in 5)"
            is_perfect = False
    elif ho_n >= 2:
        hw, hl, _ = _form_record_summary(home_overall_5[:ho_n])
        losses_cap = max(1, round(ho_n * 0.4))
        home_overall_ok = hl <= losses_cap
        if home_overall_ok:
            passed.append("Home overall form (5)")
            details["Home overall form (5)"] = f"PASS-THIN ({hw}W-{hl}L in {ho_n}, HL <= {losses_cap})"
            is_perfect = False
        else:
            failed.append("Home overall form (5)")
            details["Home overall form (5)"] = f"FAIL-THIN ({hw}W-{hl}L in {ho_n}, HL > {losses_cap})"
            is_perfect = False
    else:
        details["Home overall form (5)"] = f"SKIPPED (only {ho_n}/5 matches)"

    away_overall_5 = away_overall_5 or []
    ao_n = min(len(away_overall_5), 5)
    if ao_n >= 5:
        aw, al, _ = _form_record_summary(away_overall_5[:5])
        away_overall_ok = al >= 2 and aw <= 2
        if away_overall_ok:
            passed.append("Away overall form (5)")
            details["Away overall form (5)"] = f"PASS ({aw}W-{al}L in 5)"
        else:
            failed.append("Away overall form (5)")
            details["Away overall form (5)"] = f"FAIL ({aw}W-{al}L in 5)"
            is_perfect = False
    elif ao_n >= 2:
        aw, al, _ = _form_record_summary(away_overall_5[:ao_n])
        losses_need = max(1, round(ao_n * 0.4))
        wins_cap = max(1, round(ao_n * 0.4))
        away_overall_ok = al >= losses_need and aw <= wins_cap
        if away_overall_ok:
            passed.append("Away overall form (5)")
            details["Away overall form (5)"] = f"PASS-THIN ({aw}W-{al}L in {ao_n}, AL >= {losses_need}, AW <= {wins_cap})"
            is_perfect = False
        else:
            failed.append("Away overall form (5)")
            details["Away overall form (5)"] = f"FAIL-THIN ({aw}W-{al}L in {ao_n}, AL >= {losses_need}, AW <= {wins_cap})"
            is_perfect = False
    else:
        details["Away overall form (5)"] = f"SKIPPED (only {ao_n}/5 matches)"

    return passed, failed, details, is_perfect


# =============================================================================
# STRENGTH MODEL (Shrinkage Estimator, per-league baselines)
# =============================================================================
def get_team_strength(form_data, is_home=True, league_name=None):
    """
    Shrinkage estimator for team strength based on win rate.
    Blends exponential-decay weighted win rate with per-league baselines.
    Extra shrinkage on thin form data.
    """
    baseline = _hw_league_baseline(league_name or "") if is_home else (1.0 - _hw_league_baseline(league_name or ""))

    sample = (form_data or [])[:6]
    if not sample:
        return round(baseline, 3)

    n = len(sample)
    win_rate, eff_weight = _hw_weighted_win_rate(sample)

    adaptive_shrinkage = HOME_WIN_SHRINKAGE_WEIGHT
    if n < HW_MIN_DATA_GAMES:
        adaptive_shrinkage = max(0.45, HOME_WIN_SHRINKAGE_WEIGHT - 0.15)

    strength = adaptive_shrinkage * win_rate + (1 - adaptive_shrinkage) * baseline
    return round(max(0.1, min(0.95, strength)), 3)


def _away_strength_veto(home_strength, away_strength):
    """Block Home Win if away team is significantly stronger.

    Even with good home form, a historically dominant away side
    can hold the home team to a draw or steal a win.
    Triggers on either a 1.4x strength ratio or a 0.4 absolute gap.
    """
    if away_strength <= 0 or home_strength <= 0:
        return False, None
    if away_strength > home_strength * 1.4:
        return True, f"away_strength_{away_strength:.2f}_vs_home_{home_strength:.2f}"
    if away_strength > home_strength + 0.4:
        return True, f"away_strength_gap_{away_strength - home_strength:.2f}"
    return False, None


def _draw_risk_veto(home_data_6, away_data_6):
    """Block Home Win when the away side scores consistently even if their
    total-goal volume is low, AND the home defence isn't airtight enough
    to compensate.

    Added 2026-08-25 after a loss where the home team won 2-1... no —
    drew 2-2: home scored plenty, but the away side matched them enough
    to force a draw. apply_home_win_algorithm()'s "Away goals scored"
    check caps the SUM of away goals over 6 games, which a team can pass
    while still scoring in most individual matches (e.g. 1-1-0-1-1-0 = 4
    total, well under a cap of 5, but scored in 4/6 games — a live,
    frequent scoring threat, not a blunt one). Consistency of scoring is
    a different signal than total volume and this closes that gap.

    Only fires when the home defence ALSO isn't clearly elite (conceded
    in more than 1 of the last 6), since an away side that scores often
    against a genuinely airtight home defence is still low draw-risk.

    Tightened 2026-08-30 after Rapid Vienna 2-2 Hearts: lowered the away
    scoring-rate threshold from 4/6 (67%) to 3/6 (50%) and the "airtight"
    home-defence concession threshold from <=1/6 to <=2/6, since most
    teams concede occasionally at home. The original 4/6 threshold was
    too lenient — Hearts scored in 3/6 away games (50%) at 1 goal per
    scored game, which was enough to earn a 2-2 draw against a home side
    that conceded in 3+ of 6.
    """
    away = (away_data_6 or [])[:6]
    home = (home_data_6 or [])[:6]
    if len(away) < 4 or len(home) < 4:
        return False, None

    away_scored_count = sum(1 for m in away if m.get("gf", 0) > 0)
    away_scored_rate = away_scored_count / len(away)
    if away_scored_rate < 0.5:
        return False, None

    home_conceded_count = sum(1 for m in home if m.get("ga", 0) > 0)
    if home_conceded_count <= 2:
        return False, None

    return True, f"away_scored_{away_scored_count}_of_{len(away)}_home_conceded_{home_conceded_count}_of_{len(home)}"


def _home_draw_streak_veto(home_data_6):
    """Block Home Win if the home team has 2+ draws in their last 3 home games.

    Draws are not losses, but they are not wins either — a draw-prone home
    team is a Home Win trap. The "Home form (no losses)" rule treats a
    draw as "not a loss", so a team with 1W-5D scores 5/6 on that check
    and passes as "excellent form" despite only winning once in six.

    Added 2026-08-30 after Boyaca Chico 0-0 Fortaleza CEIF: Boyaca Chico
    was drawing frequently at home, passing all form checks but never
    actually converting those "no loss" results into wins.
    """
    recent = (home_data_6 or [])[:3]
    if len(recent) < 3:
        return False, None
    draws = sum(1 for m in recent if m.get("result") == "D")
    if draws >= 2:
        return True, f"home_draw_streak_{draws}_of_3"
    return False, None


def _away_clean_sheet_streak_veto(away_data_6):
    """Block Home Win if away kept a clean sheet in 2+ of last 3 away games.

    A team that doesn't concede away is hard to beat at home. A 0-0 or 1-0
    draw trap is likely when the away defence has locked down 2 of their
    last 3 on the road.

    Added 2026-08-30 after Boyaca Chico 0-0 Fortaleza CEIF: Fortaleza had
    kept clean sheets away, so Boyaca Chico couldn't break them down even
    at home, resulting in a 0-0 that killed the Home Win pick while the
    safer Double Chance (1X) survived.
    """
    recent = (away_data_6 or [])[:3]
    if len(recent) < 3:
        return False, None
    cs = sum(1 for m in recent if m.get("ga", 0) == 0)
    if cs >= 2:
        return True, f"away_clean_sheet_streak_{cs}_of_3"
    return False, None


def _last_home_match_veto(home_data_6):
    """Block Home Win if the home team did NOT win their most recent home game.
    A 'safe' home win pick should be coming off a home victory — momentum matters.

    Added 2026-08-30 after Alianza Lima vs Deportivo Garcilaso: a 'qualified' tier
    Home Win pick lost because Alianza Lima had not won their last home game, yet
    the form checks only looked at win-rate % not the actual last-match result.
    """
    if not home_data_6:
        return False, None
    last = home_data_6[0]
    if last.get("result") != "W":
        return True, f"last_home_not_win_{last.get('result')}"
    return False, None


def _overall_form_symmetry_veto(home_overall_5, home_overall_6, away_overall_5, away_overall_6):
    """
    Block Home Win unless home is good overall AND away is bad overall.

    HOME (overall, last 5 or 6):
      - Last 5: max 1 loss, win rate >= 50%
      - Last 6: max 2 losses ONLY if wins >= 3 (i.e. 3W-1D-2L or better)

    AWAY (overall, last 5 or 6):
      - Win rate < 50%
    """
    h5 = (home_overall_5 or [])[:5]
    h6 = (home_overall_6 or [])[:6]
    h5_w = sum(1 for m in h5 if m.get("result") == "W")
    h5_l = sum(1 for m in h5 if m.get("result") == "L")
    h6_w = sum(1 for m in h6 if m.get("result") == "W")
    h6_l = sum(1 for m in h6 if m.get("result") == "L")

    home_ok = False

    if len(h6) >= 5:
        h6_win_rate = h6_w / len(h6)
        if h6_win_rate >= 0.5:
            if h6_l <= 1:
                home_ok = True
            elif h6_l == 2 and h6_w >= 3:
                home_ok = True

    if not home_ok and len(h5) >= 4:
        h5_win_rate = h5_w / len(h5)
        if h5_l <= 1 and h5_win_rate >= 0.5:
            home_ok = True

    if not home_ok:
        return True, f"home_overall_weak_5g_{h5_w}W_{h5_l}L_6g_{h6_w}W_{h6_l}L"

    a5 = (away_overall_5 or [])[:5]
    a6 = (away_overall_6 or [])[:6]
    a5_w = sum(1 for m in a5 if m.get("result") == "W")
    a5_l = sum(1 for m in a5 if m.get("result") == "L")
    a6_w = sum(1 for m in a6 if m.get("result") == "W")
    a6_l = sum(1 for m in a6 if m.get("result") == "L")

    away_ok = False

    if len(a6) >= 5:
        a6_win_rate = a6_w / len(a6)
        if a6_win_rate < 0.5:
            away_ok = True

    if not away_ok and len(a5) >= 4:
        a5_win_rate = a5_w / len(a5)
        if a5_win_rate < 0.5:
            away_ok = True

    if not away_ok:
        return True, f"away_overall_strong_5g_{a5_w}W_{a5_l}L_6g_{a6_w}W_{a6_l}L"

    return False, None


def _cold_home_attack_away_pocket_veto(home_data_6, away_data_6):
    """Block Home Win / DC 1X when HOME attack is ice cold at venue
    (>=2 blanks in last 3) AND AWAY is a consistent live road threat.

    Viborg FF 0-2 Lyngby BK (04/09/2026 DC 1X loss):
      - Viborg blanked at home (0 goals), Lyngby scored 2 on the road.
      - A home side that can't find the net AND an away side that
        consistently scores away is a 0-2 / 1-2 trap waiting to happen.
      Pure Home Win is dead; Double Chance 1X is also at high risk because
      the home team literally can't score — 0-X becomes 0-2.
    """
    h_recent = (home_data_6 or [])[:3]
    a_recent = (away_data_6 or [])[:3]
    if len(h_recent) < 3 or len(a_recent) < 3:
        return False, None

    h_blanks = sum(1 for m in h_recent if m.get("gf", 0) == 0)
    if h_blanks < 2:
        return False, None

    a_scored = sum(1 for m in a_recent if m.get("gf", 0) > 0)
    a_wins = sum(1 for m in a_recent if m.get("result") == "W")
    if a_scored >= 2 and a_wins >= 1:
        return True, (
            f"home_blank_{h_blanks}of3_away_scored_{a_scored}_"
            f"and_won_{a_wins}_of3"
        )
    return False, None


def _leaky_home_hot_away_shootout_veto(home_data_6, away_data_6):
    """Block Home Win / DC 1X when HOME defence is leaky at venue AND
    AWAY attack fires on the road — creates a shootout where the away
    side can outscore the home favourite.

    FC Arda Kardzhali 2-3 Botev Plovdiv (04/09/2026 DC 1X loss):
      - 5-goal thriller, home scored 2 but conceded 3 and lost.
      - When home concedes >=4 in their last 3 venue games AND away has
        scored >=4 in their last 3 road games, expect a high-event
        match — 2-0 home wins become 2-3 away upsets in this profile.
      Pure Home Win is unsafe; DC 1X still dies in a 2-3 or 3-4 away win.
    """
    h_recent = (home_data_6 or [])[:3]
    a_recent = (away_data_6 or [])[:3]
    if len(h_recent) < 3 or len(a_recent) < 3:
        return False, None

    h_ga_total = sum(m.get("ga", 0) for m in h_recent)
    a_gf_total = sum(m.get("gf", 0) for m in a_recent)
    if h_ga_total >= 4 and a_gf_total >= 4:
        return True, (
            f"home_leak_{h_ga_total}ga_in_3_away_hot_{a_gf_total}gf_in_3"
        )
    return False, None


def _away_recent_road_wins_veto(away_data_6):
    """Block Home Win / DC 1X when the AWAY side has won 2+ of their
    last 3 away games.

    A team that wins consistently on their travels is confident, in form,
    and dangerous — even a 'strong home' side can drop points to them.
    Lyngby BK (Viborg 0-2 loss) and similar road-warrior profiles slip
    past overall_form_symmetry because the symmetry veto only checks
    *overall* win-rate <50% for away — which can stay <50% even while
    their last 3 AWAY games are all wins (bad overall home form dragging
    their total down).

    Added 2026-09-06 after Viborg FF 0-2 Lyngby BK DC 1X loss.
    """
    recent = (away_data_6 or [])[:3]
    if len(recent) < 3:
        return False, None
    wins = sum(1 for m in recent if m.get("result") == "W")
    if wins >= 2:
        return True, f"away_{wins}_road_wins_in_last_3"
    return False, None


def _opponent_concession_gate(opp_venue_form, opp_overall_form):
    """Hard gate: away opponent must concede frequently for home win to be viable.

    For Home Win market (leaky mode on AWAY defence):
      ✅ Standard venue:   away conceded in >= 4 of last 5 away games
      ✅ Standard overall: away conceded in >= 8 of last 10 overall games
      🔥 Elite venue:      away conceded in 5/5 of last 5 away games
      🔥 Elite overall:    away conceded in 10/10 of last 10 overall games

    Passes if ANY ONE gate is met. If all fail → HARD VETO.

    Adapted for dict-based form data (home_win_soccerbase uses match dicts
    with gf/ga keys rather than (gf, ga) tuples).
    """
    v = (opp_venue_form or [])[:5]
    v_n = len(v)
    v_conceded = sum(1 for m in v if m.get("ga", 0) >= 1)
    if v_n >= 3 and v_conceded >= 4:
        return True, f"venue_{v_conceded}/{v_n}"

    o = (opp_overall_form or [])[:10]
    o_n = len(o)
    o_conceded = sum(1 for m in o if m.get("ga", 0) >= 1)
    if o_n >= 6 and o_conceded >= 8:
        return True, f"overall_{o_conceded}/{o_n}"

    return False, f"best_v{v_conceded}/{v_n}_o{o_conceded}/{o_n}"


def hw_data_volume_penalty(home_form, away_form, home_overall, away_overall):
    n = min(
        len(home_form or []),
        len(away_form or []),
        len(home_overall or []),
        len(away_overall or []),
    )
    if n >= HW_MIN_DATA_GAMES:
        return 1.0
    if n >= 2:
        return 0.72
    return 0.50


def hw_model_gate_passes(home_strength, away_strength, model_prob_pct):
    strength_gap_ok = (home_strength - away_strength) >= HW_MIN_STRENGTH_GAP
    prob_ok = (model_prob_pct / 100.0) >= HW_MIN_MODEL_PROB
    return strength_gap_ok and prob_ok


def hw_compute_confidence_score(rule_score, max_score, model_prob_pct, decimal_odds, data_mult=1.0):
    rule_component = max(0.0, min(1.0, rule_score / max(max_score, 1)))
    model_component = max(0.0, min(1.0, model_prob_pct / 100.0))
    implied = 1.0 / max(1.05, decimal_odds)
    edge_component = max(0.0, min(1.0, (model_prob_pct / 100.0 - implied) + 0.5))
    raw = (
        HW_WEIGHT_RULES * rule_component
        + HW_WEIGHT_MODEL * model_component
        + HW_WEIGHT_EDGE * edge_component
    )
    return max(0.0, min(1.0, raw * data_mult))


def hw_tier_from_confidence(score, gate_passes, is_perfect=True):
    if score >= HW_TIER_PREMIUM_CUTOFF and gate_passes and is_perfect:
        return "perfect"
    if score >= HW_TIER_SOLID_CUTOFF:
        return "qualified"
    return "close"


def calculate_home_win_prob(home_strength, away_strength):
    diff = home_strength - away_strength
    prob = 1.0 / (1.0 + math.exp(-4.0 * diff))
    return round(prob * 100, 1)


def get_confidence(prob):
    if prob >= 70:
        return "HIGH"
    elif prob >= 58:
        return "MEDIUM"
    else:
        return "LOW"


# =============================================================================
# KELLY CRITERION
# =============================================================================
# calculate_kelly/apply_portfolio_kelly logic itself is imported from
# utils.py. These are thin wrappers that preserve this file's original
# call signatures (market-specific default odds of 2.8; no bet_type
# param since home-win recommendations aren't nested under "over"/"under").
def calculate_kelly(prob, decimal_odds=2.8, use_half=True):
    return _shared_calculate_kelly(prob, decimal_odds, use_half)


def apply_portfolio_kelly(recommendations, bankroll, max_exposure=MAX_TOTAL_EXPOSURE):
    return _shared_apply_portfolio_kelly(recommendations, None, bankroll, max_exposure)


# =============================================================================
# MATCH PROCESSING
# =============================================================================
def process_single_match(match, target_date, default_odds=2.8):
    try:
        league_name = match.get("league", "")
        home_form = get_team_form(match["home_team_id"], True, 6, target_date)
        away_form = get_team_form(match["away_team_id"], False, 6, target_date)
        home_overall_5 = get_team_overall_form(match["home_team_id"], 5, target_date)
        away_overall_5 = get_team_overall_form(match["away_team_id"], 5, target_date)
        home_overall_6 = get_team_overall_form(match["home_team_id"], 6, target_date)
        away_overall_6 = get_team_overall_form(match["away_team_id"], 6, target_date)
        away_overall_10 = get_team_overall_form(match["away_team_id"], 10, target_date)

        if len(home_form) < HW_MIN_DATA_GAMES or len(away_form) < HW_MIN_DATA_GAMES:
            return {"status": "insufficient"}

        data_mult = hw_data_volume_penalty(home_form, away_form, home_overall_5, away_overall_5)

        passed, failed, details, is_perfect = apply_home_win_algorithm(
            home_form, away_form, home_overall_5, away_overall_5
        )
        if passed is None:
            return {"status": "insufficient"}

        home_strength = get_team_strength(home_form, True, league_name=league_name)
        away_strength = get_team_strength(away_form, False, league_name=league_name)
        home_win_prob = calculate_home_win_prob(home_strength, away_strength)
        confidence = get_confidence(home_win_prob)

        score = len(passed)
        gate_passes = hw_model_gate_passes(home_strength, away_strength, home_win_prob)
        h2h_blocked, h2h_meetings, h2h_reason = _h2h_home_win_blocked(
            match["home_team_id"], match["away_team_id"], target_date
        )
        last_h2h_veto, last_h2h_reason = _hw_h2h_last_meeting_veto(h2h_meetings)
        away_strength_veto, away_strength_reason = _away_strength_veto(home_strength, away_strength)
        draw_risk_veto, draw_risk_reason = _draw_risk_veto(home_form, away_form)
        draw_streak_veto, draw_streak_reason = _home_draw_streak_veto(home_form)
        away_cs_streak_veto, away_cs_streak_reason = _away_clean_sheet_streak_veto(away_form)
        last_home_veto, last_home_reason = _last_home_match_veto(home_form)
        symmetry_veto, symmetry_reason = _overall_form_symmetry_veto(
            home_overall_5, home_overall_6, away_overall_5, away_overall_6
        )
        cold_attack_veto, cold_attack_reason = _cold_home_attack_away_pocket_veto(
            home_form, away_form
        )
        leaky_hot_veto, leaky_hot_reason = _leaky_home_hot_away_shootout_veto(
            home_form, away_form
        )
        road_wins_veto, road_wins_reason = _away_recent_road_wins_veto(away_form)
        non_league_veto, non_league_reason = non_league_reliability_veto(league_name, home_form, away_form)
        away_def_pass, away_def_label = _opponent_concession_gate(away_form, away_overall_10)

        # Strict >=90% "Home Elite" scenario (see hw_elite_gate / config):
        # a home-dominance vs away-weakness mismatch, independent of the tier.
        elite_gate, elite_detail = (False, "disabled")
        if HW_ELITE_ENABLED:
            elite_gate, elite_detail = hw_elite_gate(home_form, away_form)
            # The pattern gate alone published sub-90% picks under a "90%+"
            # banner; require the model probability to clear the shared floor too.
            if elite_gate and home_win_prob < ELITE_MIN_PROB:
                elite_gate, elite_detail = False, (
                    f"{elite_detail} · prob {home_win_prob * 100:.1f}% < {ELITE_MIN_PROB * 100:.0f}%"
                )

        weak_league = is_weak_roi_league(league_name, HW_WEAK_ROI_LEAGUE_KEYWORDS)
        cup_competition = is_weak_roi_league(league_name, HW_CUP_COMPETITION_KEYWORDS)
        cup_drop = HW_DROP_CUP_COMPETITIONS and cup_competition
        min_score = MAX_HOME_WIN_SCORE - 1 if weak_league else MAX_HOME_WIN_SCORE - 2

        # Strong-favourite override: a genuinely dominant home side may skip the
        # two shootout guards (draw-risk / leaky-home-hot-away) and clear the
        # score bar by one point.  Marginal favourites keep every guard.
        strong_favourite = (
            home_win_prob >= HW_STRONG_FAVOURITE_MIN_PROB
            and (home_strength - away_strength) >= HW_STRONG_FAVOURITE_MIN_GAP
        )
        effective_min_score = min_score
        if strong_favourite:
            effective_min_score = max(0, min_score - HW_STRONG_FAVOURITE_SCORE_TOLERANCE)

        # 2026-12-30 veto audit (1639-fixture replay of soccer_results.db):
        # `last_home_veto` and `symmetry_veto` were double-counting protections
        # already implied by the score bar + model gate.  Removing them from the
        # hard gate raised BOTH volume and win rate:
        #   baseline 55 picks @65.5% | -symmetry 73 @69.9% |
        #   -last_home 66 @66.7% | both removed 87 @70.1%
        # They are still computed below for the informational regressions log.
        qualifies = (
            score >= effective_min_score and gate_passes and not h2h_blocked
            and not (last_h2h_veto and HW_H2H_LAST_MEETING_VETO_ENABLED)
            and not away_strength_veto
            and not (draw_risk_veto and not strong_favourite)
            and not draw_streak_veto and not away_cs_streak_veto
            and not cold_attack_veto
            and not (leaky_hot_veto and not strong_favourite)
            and not road_wins_veto and not non_league_veto and away_def_pass
            and not cup_drop
        )

        league_mult = HW_WEAK_ROI_MULTIPLIER if weak_league else 1.0
        cup_mult = HW_CUP_MULTIPLIER if cup_competition else 1.0
        reg_mult = _hw_regression_penalty(home_form, away_form)
        final_mult = data_mult * league_mult * cup_mult * reg_mult

        conf_score = hw_compute_confidence_score(
            score, MAX_HOME_WIN_SCORE, home_win_prob, default_odds, final_mult
        )
        tier = hw_tier_from_confidence(conf_score, gate_passes, is_perfect) if qualifies else None

        if not qualifies:
            tier = None

        kelly_half = calculate_kelly(home_win_prob / 100, default_odds)
        if not qualifies:
            kelly_half = 0.0

        regressions = []
        if cup_drop:
            regressions.append("cup/European competition dropped")
        elif cup_competition:
            regressions.append("cup/European home edge tax")
        if reg_mult < 1.0:
            regressions.append("home win streak")
        if not away_def_pass:
            regressions.append(f"away defence gate ({away_def_label})")
        if h2h_blocked:
            regressions.append(f"h2h {h2h_reason} (home winless/bogey or away h2h advantage)")
        if last_h2h_veto:
            regressions.append(f"h2h last meeting ({last_h2h_reason})")
        if away_strength_veto:
            regressions.append(f"away strength veto ({away_strength_reason})")
        if draw_risk_veto:
            regressions.append(f"draw risk ({draw_risk_reason})")
        if draw_streak_veto:
            regressions.append(f"home draw streak ({draw_streak_reason})")
        if away_cs_streak_veto:
            regressions.append(f"away clean sheet streak ({away_cs_streak_reason})")
        if last_home_veto:
            regressions.append(f"last home match not win ({last_home_reason})")
        if symmetry_veto:
            regressions.append(f"symmetry fail ({symmetry_reason})")
        if cold_attack_veto:
            regressions.append(f"cold home attack + away pocket ({cold_attack_reason})")
        if leaky_hot_veto:
            regressions.append(f"leaky home + hot away shootout ({leaky_hot_reason})")
        if road_wins_veto:
            regressions.append(f"away recent road wins ({road_wins_reason})")
        if non_league_veto:
            regressions.append(f"non-league thin data ({non_league_reason})")

        return {
            "status": "success",
            "data": {
                "match": match,
                "score": score,
                "passed": passed,
                "details": details,
                "is_perfect": is_perfect,
                "tier": tier,
                "confidence_score": round(conf_score * 100, 1),
                "model": {
                    "home_strength": home_strength,
                    "away_strength": away_strength,
                    "strength_gap": round(home_strength - away_strength, 3),
                    "home_win_prob": home_win_prob,
                    "confidence": confidence,
                },
                "gate_passed": gate_passes,
                "h2h_blocked": h2h_blocked,
                "h2h_meetings": len(h2h_meetings),
                "last_h2h_veto": last_h2h_veto,
                "last_h2h_reason": last_h2h_reason,
                "away_strength_veto": away_strength_veto,
                "away_strength_reason": away_strength_reason,
                "draw_risk_veto": draw_risk_veto,
                "draw_risk_reason": draw_risk_reason,
                "draw_streak_veto": draw_streak_veto,
                "draw_streak_reason": draw_streak_reason,
                "away_cs_streak_veto": away_cs_streak_veto,
                "away_cs_streak_reason": away_cs_streak_reason,
                "last_home_veto": last_home_veto,
                "last_home_reason": last_home_reason,
                "symmetry_veto": symmetry_veto,
                "symmetry_reason": symmetry_reason,
                "cold_attack_veto": cold_attack_veto,
                "cold_attack_reason": cold_attack_reason,
                "leaky_hot_veto": leaky_hot_veto,
                "leaky_hot_reason": leaky_hot_reason,
                "road_wins_veto": road_wins_veto,
                "road_wins_reason": road_wins_reason,
                "non_league_veto": non_league_veto,
                "non_league_reason": non_league_reason,
                "away_defence_gate": {"passed": away_def_pass, "label": away_def_label},
                "elite_gate": elite_gate,
                "elite_detail": elite_detail,
                "data_mult": round(data_mult, 2),
                "weak_league_mult": round(league_mult, 2),
                "cup_competition": cup_competition,
                "cup_competition_mult": round(cup_mult, 2),
                "cup_dropped": cup_drop,
                "regression_mult": round(reg_mult, 2),
                "min_score_threshold": min_score,
                "effective_min_score": effective_min_score,
                "strong_favourite_override": strong_favourite,
                "kelly": round(kelly_half * 100, 2),
                "guards": {
                    "weak_roi_league": weak_league,
                    "strong_favourite_override": strong_favourite,
                    "last_h2h_veto": last_h2h_veto,
                    "last_h2h_reason": last_h2h_reason,
                    "away_strength_veto": away_strength_veto,
                    "away_strength_reason": away_strength_reason,
                    "draw_risk_veto": draw_risk_veto,
                    "draw_risk_reason": draw_risk_reason,
                    "draw_streak_veto": draw_streak_veto,
                    "draw_streak_reason": draw_streak_reason,
                    "away_cs_streak_veto": away_cs_streak_veto,
                    "away_cs_streak_reason": away_cs_streak_reason,
                    "last_home_veto": last_home_veto,
                    "last_home_reason": last_home_reason,
                    "symmetry_veto": symmetry_veto,
                    "symmetry_reason": symmetry_reason,
                    "cold_attack_veto": cold_attack_veto,
                    "cold_attack_reason": cold_attack_reason,
                    "leaky_hot_veto": leaky_hot_veto,
                    "leaky_hot_reason": leaky_hot_reason,
                    "road_wins_veto": road_wins_veto,
                    "road_wins_reason": road_wins_reason,
                    "non_league_veto": non_league_veto,
                    "non_league_reason": non_league_reason,
                    "away_defence_gate": {"passed": away_def_pass, "label": away_def_label},
                    "home_strength": round(home_strength, 3),
                    "away_strength": round(away_strength, 3),
                    "regression_penalty_applied": regressions,
                },
            }
        }
    except Exception as e:
        logger.error(
            f"Processing failed for "
            f"{match.get('home', 'N/A')} vs {match.get('away', 'N/A')}: {e}",
            exc_info=True
        )
        return {"status": "error"}


# =============================================================================
# REPORTING
# =============================================================================
def build_report(perfect, qualified, close_calls, scanned_dates, bankroll, odds, detailed=False, compact=False,
                 include_yesterday=True, include_header=True, include_footer=True, report_date=None, report_dates=None,
                 bankers=None, elite=None):
    """
    Build a clean, mobile-friendly report with all qualifying picks across scanned days.
    Returns: (report, base_date, included_perfect, included_qualified, included_close)
    """
    # market=MARKET_HOME_WIN also applies the home-win team blocklist, so clubs
    # that keep drawing as favourites are dropped here and only here.
    included_perfect = [item for item in perfect if not is_static_blocked_fixture(item.get("match", {}), market=MARKET_HOME_WIN)]
    included_qualified = [item for item in qualified if not is_static_blocked_fixture(item.get("match", {}), market=MARKET_HOME_WIN)]
    included_close = [item for item in close_calls if not is_static_blocked_fixture(item.get("match", {}), market=MARKET_HOME_WIN)]
    # The publish window: a list of dates for a multi-day board (see
    # --publish-days), or the single report_date when only one day is published.
    window = report_dates or ([report_date] if report_date else None)
    if window:
        included_perfect = filter_pick_items_by_dates(included_perfect, window)
        included_qualified = filter_pick_items_by_dates(included_qualified, window)
        included_close = filter_pick_items_by_dates(included_close, window)

    # Home-win team blocklist: these clubs keep drawing as favourites. They are
    # still analysed, but parked in a separate caution block so they stay
    # visible while never entering the picks. Integrity blocks (blocked
    # leagues/teams) are not surfaced here — those stay hard-blocked.
    caution_items = [
        item for item in (perfect + qualified + close_calls)
        if is_home_win_team_blocked_fixture(item.get("match", {}))
    ]
    if window:
        caution_items = filter_pick_items_by_dates(caution_items, window)

    # Home banker lane: strong home favourites the value rules did not qualify.
    # Blocked fixtures (integrity blocks and the home-win blacklist) are already
    # excluded — the blacklist is surfaced separately as caution above.
    banker_items = [
        item for item in (bankers or [])
        if not is_static_blocked_fixture(item.get("match", {}), market=MARKET_HOME_WIN)
    ]
    if window:
        banker_items = filter_pick_items_by_dates(banker_items, window)

    # Home "Elite" lane: the strict >=90% scenario (see hw_elite_gate). These
    # fixtures are routed exclusively here in main(), so they never overlap the
    # value lanes below. Integrity/blacklist blocks still apply.
    elite_items = [
        item for item in (elite or [])
        if not is_static_blocked_fixture(item.get("match", {}), market=MARKET_HOME_WIN)
    ]
    if window:
        elite_items = filter_pick_items_by_dates(elite_items, window)
    included_dates = scanned_dates

    base_date = scanned_dates[0] if scanned_dates else datetime.now().strftime("%Y-%m-%d")

    # Clean report (mobile-friendly)
    lines = []
    if window and not include_header and not compact:
        lines.append(f"📅 Picks for {window[0]}")
        if len(window) > 1:
            lines.append(f"   Window: {window[0]} → {window[-1]}")
        lines.append("")
    if not compact:
        if detailed and include_header:
            lines.extend(format_vip_banner("Home Win", base_date, included_dates))
        if include_header:
            lines.append("🏠 Home Win picks")
            lines.append("")
            if len(included_dates) > 1:
                lines.append(f"Dates: {included_dates[0]} to {included_dates[-1]}")
            else:
                lines.append(f"Date: {base_date}")
            lines.append("")
            if include_yesterday:
                append_yesterday_section(lines, "home_win", detailed=detailed)

    show_date = len(included_dates) > 1

    pick_idx = [0]

    def append_items(items, tier):
        for item in items:
            pick_idx[0] += 1
            m = item["match"]
            p = item["model"]
            if compact:
                lines.append(f"  {format_compact_pick_line(
                    m['home'], m['away'], 'HW', tier, p['home_win_prob'],
                    m['date'] if show_date else None,
                )}")
                continue
            extra = None
            if detailed:
                h2h_blocked_flag = item.get("h2h_blocked")
                h2h_n = item.get("h2h_meetings", 0)
                h2h_note = None
                if h2h_blocked_flag and h2h_n:
                    h2h_note = f"qualifies with H2H bogey flag raised ({h2h_n} meetings)"
                elif h2h_n and h2h_n >= 2:
                    h2h_note = f"{h2h_n} H2H meetings logged"
                adg = item.get("away_defence_gate") or {}
                adg_label = adg.get("label", "unknown")
                adg_passed = "PASS" if adg.get("passed") else "FAIL"
                defence_note = f"Away defence gate: {adg_label} ({adg_passed})"
                combined_note = f"{defence_note}"
                if h2h_note:
                    combined_note = f"{defence_note} · {h2h_note}"
                extra = format_vip_extra_lines(
                    item["kelly"], odds, item["score"], MAX_HOME_WIN_SCORE,
                    home_strength=p["home_strength"], away_strength=p["away_strength"],
                    model_prob=p["home_win_prob"],
                    market=MARKET_HOME_WIN,
                    h2h_note=combined_note,
                    rule_details=item.get("details"),
                )
            categories = describe_pick_categories(
                m["home"], m["away"], m.get("league", ""),
                market=MARKET_HOME_WIN,
                tier=tier,
                weak_roi_league=bool((item.get("guards") or {}).get("weak_roi_league")),
            )
            lines.extend(format_pick_block(
                pick_idx[0], m["home"], m["away"], m["date"],
                f"Home Win · {format_confidence_label(p['confidence'])} ({p['home_win_prob']}%)",
                extra,
                league=m.get("league"),
                categories=categories,
            ))

    # Home "Elite" lane first — the strict >=90% scenario is the headline
    # product. Rendered before the value tiers so it is never buried.
    if elite_items:
        lines.append("")
        if compact:
            lines.append("  🎯 Home Elite (90%+ scenario)")
            for item in elite_items:
                m = item["match"]
                lines.append(f"  {format_compact_pick_line(
                    m['home'], m['away'], 'HW', 'elite', item['model']['home_win_prob'],
                    m['date'] if show_date else None,
                )}")
        else:
            lines.append("  🎯 Home Elite — strict 90%+ scenario")
            lines.append("  Home dominance at home vs a side that loses away:")
            append_items(elite_items, "elite")

    if compact:
        groups = [
            (COMPACT_TIER_HEADER_PREMIUM, included_perfect),
            (COMPACT_TIER_HEADER_STRONG, included_qualified),
            (COMPACT_TIER_HEADER_WATCH, included_close),
        ]
        for tier_header, items in groups:
            if not items:
                continue
            lines.append(f"  {tier_header}")
            append_items(items, tier_header.split()[1].lower() if tier_header.split()[1].lower() in
                         ("perfect", "qualified", "close") else (
                             "perfect" if "Premium" in tier_header else
                             "qualified" if "Solid" in tier_header else "close"))
    else:
        if included_perfect:
            lines.append("")
            lines.append(f"  {PICK_TIER_PREMIUM}")
            lines.append("")
            append_items(included_perfect, "perfect")
        if included_qualified:
            lines.append("")
            lines.append(f"  {PICK_TIER_STRONG}")
            lines.append("")
            append_items(included_qualified, "qualified")
        if included_close:
            lines.append("")
            lines.append(f"  {PICK_TIER_VALUE}")
            lines.append("")
            append_items(included_close, "close")

    # Separate banker lane: strong home favourites the value rules didn't
    # qualify. Shown apart so the value picks above are never diluted.
    if banker_items:
        lines.append("")
        if compact:
            lines.append("  💷 Home bankers (not value picks)")
            for item in banker_items:
                m = item["match"]
                lines.append(f"  {format_compact_pick_line(
                    m['home'], m['away'], 'HW', None, item['model']['home_win_prob'],
                    m['date'] if show_date else None,
                )} · banker")
        else:
            lines.append("  💷 Home bankers — strong home favourites (separate lane)")
            lines.append("  Model rates these high, but they are NOT value picks:")
            for item in banker_items:
                m = item["match"]
                p = item["model"]
                lines.append("")
                lines.append(f"  💷 {m['home']} vs {m['away']}")
                lines.append(f"     Date: {m['date']}")
                if m.get("league"):
                    lines.append(f"     League: {m['league']}")
                lines.append(f"     Model: Home Win {p['home_win_prob']}% · banker (not a value pick)")

    # Separate caution block: analysed but never picked. Kept apart from the
    # tiers above so the picks stay clean.
    if caution_items:
        lines.append("")
        if compact:
            lines.append("  ⚠ Caution (not picked)")
            for item in caution_items:
                m = item["match"]
                lines.append(f"  {format_compact_pick_line(
                    m['home'], m['away'], 'HW', None, item['model']['home_win_prob'],
                    m['date'] if show_date else None,
                )} · ⚠ not picked")
        else:
            lines.append("  ⚠ Caution — analysed, not picked")
            lines.append("  Clubs on the home-win blocklist (they keep drawing as favourites):")
            for item in caution_items:
                m = item["match"]
                p = item["model"]
                lines.append("")
                lines.append(f"  ⚠ {m['home']} vs {m['away']}")
                lines.append(f"     Date: {m['date']}")
                if m.get("league"):
                    lines.append(f"     League: {m['league']}")
                lines.append(f"     Model: Home Win {p['home_win_prob']}% · on the home-win caution list")
                lines.append("     Not picked — kept separate for review")

    if not compact and include_footer:
        if detailed:
            lines.extend(format_vip_summary(
                "HOME WIN  ·  Pick summary",
                perfect, qualified, close_calls,
            ))
        lines.append("---")
        lines.append("For informational purposes only")
        lines.append("Gamble responsibly")
        lines.append("")

    report = "\n".join(lines).strip()
    if not report:
        report = "— none"
    return report, base_date, included_perfect, included_qualified, included_close


def _hw_pick_is_vetoed(data):
    """True when a hard veto (or the away-defence gate) blocked this pick.

    The Watchlist (close-calls) lane is for genuinely marginal near-misses —
    picks that scored near the bar but fell short on the score threshold or
    the model gate. A pick that a guard *vetoed* (tier None because
    `qualifies` was False) is a decision, not a marginal miss, and must not
    resurface there. The strong-favourite override already waves draw-risk
    and leaky-home/hot-away through, so those two are ignored when it applies.
    `last_home_veto` / `symmetry_veto` are excluded: they no longer block
    (2026-12-30 veto audit).
    """
    override = bool(data.get("strong_favourite_override"))
    return any([
        data.get("h2h_blocked"),
        data.get("last_h2h_veto") and HW_H2H_LAST_MEETING_VETO_ENABLED,
        data.get("away_strength_veto"),
        data.get("draw_risk_veto") and not override,
        data.get("draw_streak_veto"),
        data.get("away_cs_streak_veto"),
        data.get("cold_attack_veto"),
        data.get("leaky_hot_veto") and not override,
        data.get("road_wins_veto"),
        data.get("non_league_veto"),
        not (data.get("away_defence_gate") or {}).get("passed", True),
    ])


def hw_elite_gate(home_form, away_form):
    """Return ``(passed, detail)`` for the strict >=90% "Home Elite" scenario.

    Built from a 4,188-match scenario backtest where the only gate clearing 90%
    was a home-dominance / away-weakness MISMATCH (not the model probability):

      * home won >= HW_ELITE_HOME_WIN_RATE of its last HW_ELITE_WINDOW HOME games
      * home conceded <= HW_ELITE_HOME_GA_MAX across those home games
      * away lost >= HW_ELITE_AWAY_LOSS_RATE of its last 5 AWAY games

    ``home_form``/``away_form`` are venue-specific form lists of match dicts
    (keys ``result``/``gf``/``ga``). Both sides need HW_ELITE_MIN_GAMES.
    """
    home = list(home_form or [])[:HW_ELITE_WINDOW]
    away = list(away_form or [])[:HW_ELITE_WINDOW]
    if len(home) < HW_ELITE_MIN_GAMES or len(away) < HW_ELITE_MIN_GAMES:
        return False, "thin data"

    home_wins = sum(1 for m in home if m.get("result") == "W")
    home_ga = sum(int(m.get("ga") or 0) for m in home)
    home_win_rate = home_wins / len(home)

    away_last5 = away[:5]
    away_losses = sum(1 for m in away_last5 if m.get("result") == "L")
    away_loss_rate = away_losses / len(away_last5)

    detail = (
        f"home {home_wins}/{len(home)} won ({home_win_rate:.0%}) · "
        f"home GA {home_ga} · away {away_losses}/{len(away_last5)} lost ({away_loss_rate:.0%})"
    )
    passed = (
        home_win_rate >= HW_ELITE_HOME_WIN_RATE
        and home_ga <= HW_ELITE_HOME_GA_MAX
        and away_loss_rate >= HW_ELITE_AWAY_LOSS_RATE
    )
    return passed, detail


def hw_lane_for_pick(data):
    """Return the lane a processed Home Win pick belongs to.

    One of: 'perfect', 'qualified', 'close' (both 'close' and 'watchlist'
    feed the 👀 Watchlist lane), or None (not surfaced). A vetoed pick never
    lands in the Watchlist: the near-miss branch requires no fired veto.

    The Watchlist lane is retired by default (see config.HW_ALLOW_WATCHLIST):
    when it is off, only 'perfect' and 'qualified' survive and every close /
    near-miss pick returns None.
    """
    tier = data.get("tier")
    if tier == "perfect":
        return "perfect"
    if tier == "qualified":
        # `last_home_veto` no longer demotes a qualified pick (2026-12-30 veto
        # audit: it blocked winners — see process_single_match).  The strong-
        # favourite override already waved the draw-risk veto through there, so
        # don't re-demote those picks.
        draw_risk_ok = (
            not data.get("draw_risk_veto", False)
            or data.get("strong_favourite_override", False)
        )
        if draw_risk_ok:
            return "qualified"
        return "close" if HW_ALLOW_WATCHLIST else None
    if not HW_ALLOW_WATCHLIST:
        return None
    if tier == "close":
        return "close"
    if data.get("score", 0) >= MAX_HOME_WIN_SCORE - 2 and not _hw_pick_is_vetoed(data):
        return "watchlist"
    return None


# =============================================================================
# MAIN
# =============================================================================
def main():
    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass
    parser = argparse.ArgumentParser(
        description="Home Win Predictor with Strength Model + Kelly"
    )
    parser.add_argument(
        "date",
        nargs="?",
        default=datetime.now().strftime("%Y-%m-%d"),
        help="Start date (YYYY-MM-DD)"
    )
    parser.add_argument(
        "--scheduled",
        action="store_true",
        help="Only include scheduled (upcoming) matches"
    )
    parser.add_argument(
        "--bankroll",
        type=float,
        default=1000.0,
        help="Total bankroll in currency units"
    )
    parser.add_argument(
        "--odds",
        type=float,
        default=2.8,
        help="Average decimal odds for Home Win"
    )
    parser.add_argument(
        "--clear-cache",
        action="store_true",
        help="Clear the SQLite cache before running"
    )
    parser.add_argument(
        "--days",
        type=int,
        default=None,
        help="Number of days to scan starting from the date (default: 4, weekends: 6)"
    )
    parser.add_argument(
        "--publish-date",
        default=None,
        help="Date for Telegram daily picks (default: today). Filters Telegram output only.",
    )
    parser.add_argument(
        "--publish-days",
        type=int,
        default=1,
        help="Number of consecutive days to publish from --publish-date (default: 1). "
             "Values >1 put picks from several upcoming days on one board.",
    )
    args = parser.parse_args()

    if args.clear_cache:
        cache.clear()

    start_date = datetime.strptime(args.date, "%Y-%m-%d")
    scan_days = args.days
    if scan_days is None:
        scan_days = 6 if start_date.weekday() >= 4 else 4

    # Publish window: the day(s) whose picks appear on the board. The scan always
    # starts at args.date, so widen it to cover the whole window when needed.
    publish_days = max(1, args.publish_days or 1)
    publish_date = args.publish_date or datetime.now().strftime("%Y-%m-%d")
    publish_start = datetime.strptime(publish_date, "%Y-%m-%d")
    publish_dates = [
        (publish_start + timedelta(days=i)).strftime("%Y-%m-%d")
        for i in range(publish_days)
    ]
    scan_days = max(scan_days, (publish_start - start_date).days + publish_days)
    perfect, qualified, close_calls = [], [], []
    bankers = []
    elite = []
    scanned_dates = []

    print(f"Starting Home Win analysis from {args.date}...")

    for day_offset in range(scan_days):
        current_date = start_date + timedelta(days=day_offset)
        date_str = current_date.strftime("%Y-%m-%d")
        scanned_dates.append(date_str)

        fixtures = fetch_soccerbase_fixtures(date_str)
        seen = set()
        unique_fixtures = []
        for f in fixtures:
            key = (f["home_team_id"], f["away_team_id"], f["league"])
            if key not in seen and f["home_team_id"] and f["away_team_id"]:
                if not args.scheduled or f["status"] == "Scheduled":
                    seen.add(key)
                    unique_fixtures.append(f)

        if not unique_fixtures:
            logger.info(f"No fixtures to process on {date_str}")
            continue

        print(f"   Processing {len(unique_fixtures)} matches on {date_str}...")

        with ThreadPoolExecutor(max_workers=MAX_WORKERS) as executor:
            futures = {
                executor.submit(process_single_match, match, date_str, args.odds): match
                for match in unique_fixtures
            }
            for future in as_completed(futures):
                try:
                    res = future.result(timeout=60)
                except Exception as e:
                    logger.error(f"Future timeout/error: {e}")
                    continue

                if res["status"] == "insufficient":
                    pass
                elif res["status"] == "success":
                    data = res["data"]
                    # Hard-drop cup/European ties: they must not enter any lane,
                    # including the separate banker lane below.
                    if data.get("cup_dropped"):
                        continue
                    tier = data.get("tier")
                    prob = (data.get("model") or {}).get("home_win_prob") or 0
                    # Strict >=90% "Home Elite" lane: routed EXCLUSIVELY here so
                    # the elite fixtures are never diluted by (or duplicated in)
                    # the value lanes. See hw_elite_gate / HW_ELITE_* config.
                    if data.get("elite_gate"):
                        elite.append(data)
                        continue
                    lane = hw_lane_for_pick(data)
                    if lane == "perfect":
                        perfect.append(data)
                    elif lane == "qualified":
                        qualified.append(data)
                    elif lane in ("close", "watchlist"):
                        close_calls.append(data)
                    # Separate "banker" lane: the model rates this a very strong
                    # home favourite, but the value rules did not qualify it
                    # (missed the score bar / a veto fired). Never a value pick.
                    # Retired by default (HW_BANKER_ENABLED) — it settled at
                    # 55.3% and is superseded by the Elite lane.
                    if HW_BANKER_ENABLED and tier is None and prob >= HW_BANKER_MIN_PROB:
                        bankers.append(data)

    # Apply portfolio Kelly cap
    all_recs = perfect + qualified + close_calls
    apply_portfolio_kelly(all_recs, args.bankroll, MAX_TOTAL_EXPOSURE)

    # Build and output reports (both free and detailed)
    free_report, base_date, included_perfect, included_qualified, included_close = build_report(
        perfect, qualified, close_calls, scanned_dates, args.bankroll, args.odds, detailed=False,
        bankers=bankers, elite=elite,
    )
    telegram_report, _, _, _, _ = build_report(
        perfect, qualified, close_calls, scanned_dates, args.bankroll, args.odds,
        detailed=False, compact=False,
        include_yesterday=False, include_header=False, include_footer=False,
        report_dates=publish_dates, bankers=bankers, elite=elite,
    )
    detailed_report, _, _, _, _ = build_report(
        perfect, qualified, close_calls, scanned_dates, args.bankroll, args.odds, detailed=True,
        bankers=bankers, elite=elite,
    )

    # Output free report (default)
    print("\n===EMAIL_START===")
    print(free_report)
    print("===EMAIL_END===")
    write_telegram_section(telegram_report, world_telegram_name("hw_telegram.txt"))

    # Save detailed report to file
    detailed_report_path = f"home_win_vip_report_{base_date}.txt"
    with open(detailed_report_path, "w", encoding="utf-8") as f:
        f.write(detailed_report)

    # Save JSON
    output_path = f"home_win_report_{base_date}.json"
    with open(output_path, "w", encoding="utf-8") as f:
        json.dump({
            "metadata": {
                "scanned_window": scanned_dates,
                "bankroll": args.bankroll,
                "odds": args.odds,
                "max_exposure": MAX_TOTAL_EXPOSURE,
                "generated_at": datetime.now().isoformat()
            },
            "perfect": perfect,
            "qualified": qualified,
            "close_calls": close_calls,
            "bankers": bankers,
            "elite": elite,
        }, f, indent=2, default=str)

    # Record predictions for tracking
    # IMPORTANT: Use original tier buckets (not build_report's included_*) so
    # statistically-blocked leagues are still recorded with published=false.
    # record_predictions() handles the published flag internally via
    # is_statistical_block_only() and fully skips only static/integrity blocks.
    try:
        hw_picks = []
        # Record only the picks advertised on the publish window (see oo05).
        all_hw = filter_pick_items_by_dates(perfect + qualified + close_calls, publish_dates)
        for pick in all_hw:
            tier = pick.get("tier") or (
                "perfect" if pick in perfect else
                "qualified" if pick in qualified else "close"
            )
            hw_picks.append({
                "league": pick["match"]["league"],
                "home": pick["match"]["home"],
                "away": pick["match"]["away"],
                "date": pick["match"]["date"],
                "confidence": tier,
                # Record the model probability so this lane can be audited and
                # probability-banded after the fact, exactly like BTTS and the
                # basketball lanes already are.
                "prob": (pick.get("model") or {}).get("home_win_prob"),
            })
        stats = record_predictions(base_date, hw_picks, [])
        if stats["added"]:
            print(f"Predictions recorded for performance tracking ({stats['added']} new)")
        elif stats["skipped"]:
            print(f"Predictions already recorded ({stats['skipped']} skipped)")
    except Exception as e:
        print(f"Could not record predictions: {e}")

    # Track the blocked clubs in a SEPARATE file so the picks/stats stay clean,
    # but the block can still be reviewed later.
    try:
        caution_picks = []
        for pick in filter_pick_items_by_dates(perfect + qualified + close_calls, publish_dates):
            m = pick.get("match", {})
            if is_home_win_team_blocked_fixture(m):
                caution_picks.append({
                    "league": m.get("league"),
                    "home": m.get("home"),
                    "away": m.get("away"),
                    "date": m.get("date"),
                    "confidence": pick.get("tier") or "qualified",
                    "prob": (pick.get("model") or {}).get("home_win_prob"),
                })
        if caution_picks:
            cstats = record_caution_predictions(base_date, caution_picks)
            if cstats["added"]:
                print(f"Caution picks tracked separately ({cstats['added']} new)")
    except Exception as e:
        print(f"Could not record caution picks: {e}")

    # Track the banker lane in the SAME separate file (its own list), so the
    # value stats stay clean but the banker lane can be measured on its own.
    try:
        banker_picks = []
        for pick in filter_pick_items_by_dates(bankers, publish_dates):
            m = pick.get("match", {})
            if is_static_blocked_fixture(m, market=MARKET_HOME_WIN):
                continue
            banker_picks.append({
                "league": m.get("league"),
                "home": m.get("home"),
                "away": m.get("away"),
                "date": m.get("date"),
                "confidence": (pick.get("model") or {}).get("confidence"),
                "prob": (pick.get("model") or {}).get("home_win_prob"),
            })
        if banker_picks:
            bstats = record_caution_predictions(base_date, banker_picks, kind="banker")
            if bstats["added"]:
                print(f"Banker picks tracked separately ({bstats['added']} new)")
    except Exception as e:
        print(f"Could not record banker picks: {e}")

    # Track the strict >=90% Home Elite lane in its own list so it can be
    # measured against the 90% target without touching the value stats.
    try:
        elite_picks = []
        for pick in filter_pick_items_by_dates(elite, publish_dates):
            m = pick.get("match", {})
            if is_static_blocked_fixture(m, market=MARKET_HOME_WIN):
                continue
            elite_picks.append({
                "league": m.get("league"),
                "home": m.get("home"),
                "away": m.get("away"),
                "date": m.get("date"),
                "confidence": "elite",
                "prob": (pick.get("model") or {}).get("home_win_prob"),
            })
        if elite_picks:
            estats = record_caution_predictions(base_date, elite_picks, kind="elite")
            if estats["added"]:
                print(f"Elite picks tracked separately ({estats['added']} new)")
    except Exception as e:
        print(f"Could not record elite picks: {e}")

    print(f"\nReport saved: {output_path}")
    print(f"VIP report saved: {detailed_report_path}")


if __name__ == "__main__":
    main()
