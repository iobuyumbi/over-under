#!/usr/bin/env python3
"""Banker (A+) tier — the strict, out-of-sample-validated "near-certain" cohort.

These five rules were derived from the offline feature reconstruction
(tempfile/all_features.json, produced by tempfile/feat_scan.py) by
tempfile/hundo2.py: single conditions were ranked by min(train_wr, test_wr)
on a 60/40 date split, and only conditions that held strongly on BOTH halves
were kept. They are pure form signals, all available at prediction time.

Live honesty caveat: this is NOT literally a 100% category. The combined
cohort settles at roughly 83% (vs ~74% book baseline) and is ~7% of published
volume. Per-market OOS rate:
  Home Win   ~78%   Over 2.5  ~82%   BTTS Yes  ~75%
  O0.5 Home  ~93%   O0.5 Away ~88%

Rules (each takes the engine's shared (gf, ga) form tuples, most-recent first):
  Home Win   : home unbeaten (0 losses) over its last 5 overall games
  Over 2.5   : away averages >= 2.8 goals/game over its last 6 away games
  BTTS Yes   : home averages >= 2.6 goals/game over its last 5 home games
  O0.5 Home  : away failed to score in each of its last 3 away games
  O0.5 Away  : away won >= 8 of its last 10 overall games

Each engine evaluates the rule for the markets it predicts and writes a small
sidecar (banker_picks_<market>_<date>.json) that curate_picks.py reads to
surface the Banker tier. VIP reports and Telegram output are left untouched.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path


def _window(form, n):
    """Most-recent n results from a (gf, ga) list (fewer when unavailable).

    Matches the offline windows (w3/w5/w6/w10) exactly: they are partial when
    the team has played fewer than n games, so no full-window padding here.
    """
    return list(form or [])[:n]


def _gf_per(form):
    return (sum(gf for gf, _ in form) / len(form)) if form else 0.0


def _wins(form):
    return sum(1 for gf, ga in form if gf > ga)


def _losses(form):
    return sum(1 for gf, ga in form if gf < ga)


def _scored(form):
    return sum(1 for gf, _ in form if gf > 0)


# ── Rules: each returns (is_banker, reason) ────────────────────────────────

def banker_home_win(home_overall):
    """Home Win: home team unbeaten over its last 5 overall games."""
    f = _window(home_overall, 5)
    if f and _losses(f) == 0:
        return True, f"Home unbeaten in last {len(f)} overall"
    return False, ""


def banker_over25(away_away):
    """Over 2.5: away team scoring heavily away (avg >= 2.8 over last 6 away)."""
    f = _window(away_away, 6)
    if _gf_per(f) >= 2.8:
        return True, f"Away {_gf_per(f):.1f} goals/game in last {len(f)} away"
    return False, ""


def banker_btts_yes(home_home):
    """BTTS Yes: home team scoring heavily at home (avg >= 2.6 over last 5 home)."""
    f = _window(home_home, 5)
    if _gf_per(f) >= 2.6:
        return True, f"Home {_gf_per(f):.1f} goals/game in last {len(f)} home"
    return False, ""


def banker_oo05_home(away_away):
    """O0.5 Home: the away side was blanked in each of its last 3 away games."""
    f = _window(away_away, 3)
    if f and _scored(f) == 0:
        return True, f"Away blanked in last {len(f)} away"
    return False, ""


def banker_oo05_away(away_overall):
    """O0.5 Away: the away side won >= 8 of its last 10 overall games."""
    f = _window(away_overall, 10)
    if _wins(f) >= 8:
        return True, f"Away won {_wins(f)}/{len(f)} overall"
    return False, ""


# ── Sidecar writer ─────────────────────────────────────────────────────────

def pick_entry(match, market, side, reason):
    """Uniform banker entry shared by every engine and read by curate_picks."""
    return {
        "market": market,
        "side": side,
        "league": match.get("league", ""),
        "home": match.get("home", ""),
        "away": match.get("away", ""),
        "date": str(match.get("date", ""))[:10],
        "reason": reason,
    }


def write_banker_sidecar(market, base_date, picks, directory="."):
    """Write banker_picks_<market>_<date>.json (always, even when empty)."""
    path = Path(directory) / f"banker_picks_{market}_{base_date}.json"
    payload = {
        "market": market,
        "date": base_date,
        "generated_at": datetime.now().isoformat(),
        "picks": list(picks),
    }
    path.write_text(
        json.dumps(payload, indent=2, ensure_ascii=False, default=str),
        encoding="utf-8",
    )
    return path
