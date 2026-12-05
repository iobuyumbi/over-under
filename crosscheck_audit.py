#!/usr/bin/env python3
"""Grade the cross-check-agreed picks (the "agreed cohort").

``site_crosscheck.py`` records every pick that BOTH our board and the external
sites agreed on into ``crosscheck_agreed.json``.  Those are the picks meant to be
safest, so this tool joins them to ``prediction_history.json`` once results land
and reports their settled hit-rate by league and market/side.  Any league whose
agreed picks fall below the bar is flagged 🔴 — so a league that quietly starts
failing surfaces even while the board keeps publishing it.

With ``--telegram`` the report is posted only when something is flagged (a clean
day stays silent).  Flag-only: it never changes picks, results, or history.

``--all-leagues`` widens the lens beyond the agreed cohort: it scans EVERY
league in ``prediction_history.json`` over the tracker's rolling window and
reports the two failure modes that betray logic on a particular market:

  A. below-bar win rate  — a league that under-performs on one market (using
     the exact auto-block threshold prediction_tracker applies), and
  B. strong-pick losses  — a league that loses even our ``perfect``-tier picks
     on that market, and
  C. teams that don't deliver — a specific team our pick leans on (the home
     side expected to win, or the side expected to score) that keeps failing.

Usage:
  python crosscheck_audit.py
  python crosscheck_audit.py --telegram
  python crosscheck_audit.py --min-sample 5 --bar 0.50 --out crosscheck_audit.txt
  python crosscheck_audit.py --all-leagues
  python crosscheck_audit.py --all-leagues --telegram
  python crosscheck_audit.py --failures --all-time            # match-level back-test
  python crosscheck_audit.py --failures --team Stevenage      # one team only
"""

from __future__ import annotations

import argparse
import difflib
import json
import logging
import sys
import time
from collections import defaultdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Dict, List, Optional, Tuple

# Silence prediction_tracker's import-time INFO line (blocked-region count) so the
# audit's stdout stays clean for redirects and Telegram previews.
logging.getLogger("prediction_tracker").setLevel(logging.WARNING)
import prediction_tracker as pt  # noqa: E402
import statarea_compare as sa  # noqa: E402

AGREED_FILE = Path("crosscheck_agreed.json")
SETTLED = frozenset({"win", "loss", "push"})
# "strongest picks" tier for the all-leagues scan (top confidence level stored).
_HIGH_CONF = frozenset({"perfect"})

# cross-check market -> (history section, expected "prediction" value or None)
_SECTION = {
    "over": ("over_under", "over"),
    "under": ("over_under", "under"),
    "home_win": ("home_win", None),
    "btts": ("btts", None),
    "oo05": ("oo05", None),
}
# Extra prediction guard so the two sides of a split market never collide.
_SIDE_PREDICTION = {
    ("btts", "yes"): "yes",
    ("btts", "no"): "no",
    ("oo05", "home"): "home_team_goals",
    ("oo05", "away"): "away_team_goals",
}
ORDER = [("over", ""), ("under", ""), ("home_win", ""),
         ("btts", "yes"), ("btts", "no"), ("oo05", "home"), ("oo05", "away")]


def market_label(market: str, side: str) -> str:
    if market == "over":
        return "Over 2.5"
    if market == "under":
        return "Under 2.5"
    if market == "home_win":
        return "Home Win"
    if market == "btts":
        return "BTTS " + ("No" if side == "no" else "Yes")
    if market == "oo05":
        return "Away to Score" if side == "away" else "Home to Score"
    return market


def _norm(name: str) -> str:
    return sa._resolve_alias(sa._norm(name))


def _is_settled(pick: dict) -> bool:
    return str(pick.get("result") or "").strip().lower() in SETTLED


def _build_index(history: dict) -> Dict[tuple, dict]:
    """Index history picks by (section, date, home, away); prefer settled copies."""
    index: Dict[tuple, dict] = {}
    for section in ("home_win", "over_under", "btts", "oo05"):
        for pick in history.get(section) or []:
            date = str(pick.get("date", ""))[:10]
            key = (section, date, _norm(pick.get("home_team")), _norm(pick.get("away_team")))
            prev = index.get(key)
            if prev is None or _is_settled(pick) and not _is_settled(prev):
                index[key] = pick
    return index


def _fuzzy(index: Dict[tuple, dict], section: str, date: str, rec: dict) -> Optional[dict]:
    """Same-section, same-date fallback for abbreviated/spelled-out team names."""
    nh, na = _norm(rec.get("home")), _norm(rec.get("away"))
    best, best_score = None, 0.0
    for (sec, d, h, a), pick in index.items():
        if sec != section or d != date:
            continue
        score = (difflib.SequenceMatcher(None, nh, h).ratio()
                 + difflib.SequenceMatcher(None, na, a).ratio())
        if score > best_score:
            best, best_score = pick, score
    return best if best_score >= 1.4 else None


def settle(rec: dict, index: Dict[tuple, dict]) -> Tuple[str, Optional[dict]]:
    """Return (status, pick) where status is win/loss/push/pending/missing."""
    section, expected = _SECTION.get(rec.get("market"), (None, None))
    if section is None:
        return "missing", None
    date = str(rec.get("date", ""))[:10]
    key = (section, date, _norm(rec.get("home")), _norm(rec.get("away")))
    pick = index.get(key) or _fuzzy(index, section, date, rec)
    if pick is None:
        return "missing", None
    want = _SIDE_PREDICTION.get((rec.get("market"), rec.get("side")), expected)
    if want is not None and str(pick.get("prediction", "")).strip().lower() != want:
        return "missing", None
    result = str(pt.resolve_pick_result(pick) or "").strip().lower()
    return (result, pick) if result in SETTLED else ("pending", pick)


def run_audit(recs: List[dict], index: Dict[tuple, dict], today: str):
    per = defaultdict(lambda: {"w": 0, "l": 0, "p": 0})
    by_league = defaultdict(lambda: {"w": 0, "l": 0, "p": 0})
    pending = missing = 0
    for rec in recs:
        status, _ = settle(rec, index)
        if status == "pending":
            pending += 1
            continue
        if status == "missing":
            # A pick dated today or later is simply not in history yet -> pending,
            # not a matching failure.
            if str(rec.get("date", ""))[:10] >= today:
                pending += 1
            else:
                missing += 1
            continue
        market, side = rec.get("market", ""), rec.get("side", "")
        league = rec.get("league") or "?"
        pos = status[0]  # w / l / p
        per[(market, side)][pos] += 1
        by_league[(league, market, side)][pos] += 1
    return per, by_league, pending, missing


def _rate(c: dict) -> Tuple[float, int]:
    decided = c["w"] + c["l"]
    return (c["w"] / decided if decided else 0.0), decided


# --------------------------------------------------------------------------- #
# All-leagues whole-history scan (--all-leagues)
# --------------------------------------------------------------------------- #

def _pick_market(section: str, pick: dict) -> Tuple[Optional[str], str]:
    """Map a history pick to our (market, side) vocabulary, or (None, "")."""
    if section == "home_win":
        return "home_win", ""
    pred = str(pick.get("prediction", "")).strip().lower()
    if section == "over_under":
        if pred == "over":
            return "over", ""
        if pred == "under":
            return "under", ""
    elif section == "btts":
        if pred in ("yes", "btts_yes", "btts yes"):
            return "btts", "yes"
        if pred in ("no", "btts_no", "btts no"):
            return "btts", "no"
    elif section == "oo05":
        if pred == "home_team_goals":
            return "oo05", "home"
        if pred == "away_team_goals":
            return "oo05", "away"
    return None, ""


def _team_expectation(section: str, market: str, side: str, pick: dict):
    """(label, team) for the team our pick leans on, else (None, None).

    Home Win -> the home team is expected to win; Home/Away to Score -> that
    side's team is expected to score. Over/Under and BTTS have no subject team.
    """
    if market == "home_win":
        return "Home Win", (pick.get("home_team") or None)
    if market == "oo05":
        team = pick.get("home_team") if side == "home" else pick.get("away_team")
        return "To Score", (team or None)
    return None, None


TEAM_ORDER = ["Home Win", "To Score"]


def scan_all_leagues(history: dict, today: str, window_days: int,
                     team_min: int = 4, bar: float = 0.50, conf_loss_min: int = 2):
    """Scan every league AND every subject team for the failure modes.

    Returns ``(below_rows, conf_rows, team_rows)`` over the rolling ``window_days``:
      below_rows: (market, side, league, w, l, rate, decided)
      conf_rows:  (market, side, league, conf_w, conf_l)
      team_rows:  (market, side, team, w, l, rate, decided, conf_w, conf_l)

    A team is flagged when it has at least ``team_min`` decided picks and wins
    under ``bar`` of them, OR it has burned at least ``conf_loss_min`` of our
    perfect-tier picks. Pass ``window_days=None`` to scan the whole history.
    """
    cutoff = (None if window_days is None else
              datetime.strptime(today[:10], "%Y-%m-%d").date() - timedelta(days=max(0, window_days)))
    agg = defaultdict(lambda: {"w": 0, "l": 0, "p": 0})
    conf = defaultdict(lambda: {"w": 0, "l": 0})
    tagg = defaultdict(lambda: {"w": 0, "l": 0, "p": 0})
    tconf = defaultdict(lambda: {"w": 0, "l": 0})
    for section in ("home_win", "over_under", "btts", "oo05"):
        for pick in history.get(section) or []:
            league = pick.get("league")
            if not league:
                continue
            pick_date = pt._parse_pick_date(pick.get("date"))
            if cutoff and pick_date and pick_date < cutoff:
                continue
            market, side = _pick_market(section, pick)
            if market is None:
                continue
            result = str(pt.resolve_pick_result(pick) or "").strip().lower()
            if result not in SETTLED:
                continue
            strong = str(pick.get("confidence", "")).strip().lower() in _HIGH_CONF and result != "push"
            agg[(market, side, league)][result[0]] += 1
            if strong:
                conf[(market, side, league)][result[0]] += 1
            label, team = _team_expectation(section, market, side, pick)
            if label and team:
                tagg[(label, team)][result[0]] += 1
                if strong:
                    tconf[(label, team)][result[0]] += 1

    below_rows = []
    for (market, side, league), c in agg.items():
        decided = c["w"] + c["l"]
        if decided < 1:
            continue
        rate = c["w"] / decided
        bucket = pt._league_bucket_key(league)
        if pt._auto_block_threshold_hit(
            decided, rate, is_weak_roi_bucket=pt._is_weak_roi_bucket_key(bucket)
        ):
            below_rows.append((market, side, league, c["w"], c["l"], rate, decided))

    conf_rows = [
        (market, side, league, c["w"], c["l"])
        for (market, side, league), c in conf.items() if c["l"] >= 1
    ]

    team_rows = []
    for (label, team), c in tagg.items():
        decided = c["w"] + c["l"]
        if decided < 1:
            continue
        rate = c["w"] / decided
        tc = tconf.get((label, team), {"w": 0, "l": 0})
        below = decided >= team_min and rate < bar
        burned = tc["l"] >= conf_loss_min
        if below or burned:
            team_rows.append((label, team, c["w"], c["l"], rate, decided, tc["w"], tc["l"]))

    return below_rows, conf_rows, team_rows


def render_all_leagues(below_rows, conf_flagged, team_rows, date, window_days, conf_loss_min):
    wlabel = "all-time" if window_days is None else f"last {window_days}d"
    lines = [
        "=" * 72,
        f"  ALL-LEAGUES MARKET AUDIT  ·  {date}  ·  {wlabel}",
        "=" * 72,
        "",
        "  A. Below-bar win rate — a league under-performing on one market",
        "     (flagged using the same rule prediction_tracker auto-blocks on)",
        "",
    ]
    by_market = defaultdict(list)
    for row in below_rows:
        by_market[(row[0], row[1])].append(row)
    if not below_rows:
        lines.append("    (none — every league-market is above bar)")
    else:
        keys = ORDER + [k for k in by_market if k not in ORDER]
        for key in keys:
            rows = by_market.get(key)
            if not rows:
                continue
            lines.append(f"  {market_label(*key)}")
            for _, _, league, w, l, rate, decided in sorted(rows, key=lambda r: (r[5], -r[6])):
                lines.append(f"    🔴 {league[:44].ljust(44)}  {w}-{l}  {rate * 100:3.0f}%  n{decided}")
            lines.append("")
    lines.append("")
    lines.append(f"  B. Strong-pick (perfect-tier) losses by league-market  (≥ {conf_loss_min} lost)")
    lines.append("")
    if not conf_flagged:
        lines.append("    (none)")
    else:
        by_conf = defaultdict(list)
        for row in conf_flagged:
            by_conf[(row[0], row[1])].append(row)
        keys = ORDER + [k for k in by_conf if k not in ORDER]
        for key in keys:
            rows = by_conf.get(key)
            if not rows:
                continue
            lines.append(f"  {market_label(*key)}")
            for _, _, league, cw, cl in sorted(rows, key=lambda r: -r[4]):
                lines.append(f"    🔴 {league[:44].ljust(44)}  {cw}W-{cl}L on perfect picks")
            lines.append("")
    lines.append("")
    lines.append("  C. Teams that don't deliver when expected")
    lines.append("     (our pick leans on this team — it's the home side expected to win,")
    lines.append("      or the side expected to score — and it keeps failing)")
    lines.append("")
    if not team_rows:
        lines.append("    (none)")
    else:
        by_team = defaultdict(list)
        for row in team_rows:
            by_team[row[0]].append(row)
        keys = TEAM_ORDER + [k for k in by_team if k not in TEAM_ORDER]
        for key in keys:
            rows = by_team.get(key)
            if not rows:
                continue
            lines.append(f"  {key} (expected)")
            for _, team, w, l, rate, decided, cw, cl in sorted(rows, key=lambda r: (r[4], -r[5])):
                extra = f"  · {cl}L on perfect" if cl else ""
                lines.append(f"    🔴 {team[:44].ljust(44)}  {w}-{l}  {rate * 100:3.0f}%  "
                             f"n{decided}{extra}")
            lines.append("")
    lines.append("")
    return lines


def render_telegram_all(below_rows, conf_flagged, team_rows, date, window_days) -> str:
    wlabel = "all-time" if window_days is None else f"last {window_days}d"
    lines = [f"🔎 All-leagues market audit  ·  {date}  ·  {wlabel}", ""]
    if below_rows:
        lines.append(f"⚠ {len(below_rows)} league-market(s) below bar:")
        for market, side, league, w, l, rate, decided in sorted(
            below_rows, key=lambda r: (r[0], r[1], r[5])
        ):
            lines.append(f"  🔴 {market_label(market, side)} — {league}  "
                         f"({w}-{l}, {rate * 100:.0f}% n{decided})")
        lines.append("")
    if conf_flagged:
        lines.append(f"⚠ {len(conf_flagged)} league-market(s) losing our strongest picks:")
        for market, side, league, cw, cl in sorted(conf_flagged, key=lambda r: (r[0], r[1], -r[4])):
            lines.append(f"  🔴 {market_label(market, side)} — {league}  ({cw}W-{cl}L on perfect picks)")
        lines.append("")
    if team_rows:
        lines.append(f"⚠ {len(team_rows)} team(s) not delivering when expected:")
        for label, team, w, l, rate, decided, cw, cl in sorted(
            team_rows, key=lambda r: (r[0], r[4])
        ):
            lines.append(f"  🔴 {label} — {team}  ({w}-{l}, {rate * 100:.0f}% n{decided})")
    return "\n".join(lines).rstrip()


# --------------------------------------------------------------------------- #
# Match-level back-test: individual losses where a team was expected to deliver
# --------------------------------------------------------------------------- #

def scan_failures(history: dict, today: str, window_days: int,
                  team: Optional[str] = None) -> List[dict]:
    """Every settled LOSS on an expectation market, as one row per match.

    These are the matches where our pick leaned on a team that then failed to
    win (Home Win) or to score (Home/Away to Score). ``team`` optionally
    narrows to a substring of the team name. Pass ``window_days=None`` for all-time.
    """
    cutoff = (None if window_days is None else
              datetime.strptime(today[:10], "%Y-%m-%d").date() - timedelta(days=max(0, window_days)))
    rows = []
    for section in ("home_win", "oo05"):
        for pick in history.get(section) or []:
            league = pick.get("league")
            if not league:
                continue
            pick_date = pt._parse_pick_date(pick.get("date"))
            if cutoff and pick_date and pick_date < cutoff:
                continue
            market, side = _pick_market(section, pick)
            if market is None:
                continue
            if str(pt.resolve_pick_result(pick) or "").strip().lower() != "loss":
                continue
            label, subject = _team_expectation(section, market, side, pick)
            if not label or not subject:
                continue
            if team and team.lower() not in str(subject).lower():
                continue
            rows.append({
                "date": str(pick.get("date", ""))[:10],
                "league": league,
                "home": pick.get("home_team", ""),
                "away": pick.get("away_team", ""),
                "label": label,
                "team": subject,
                "confidence": str(pick.get("confidence", "")).strip() or "?",
                "score": pick.get("final_score") or "?",
            })
    return rows


def render_failures(rows: List[dict], date: str, window_days: int,
                    team: Optional[str] = None) -> List[str]:
    dates = [r["date"] for r in rows if r["date"]]
    span = f"{min(dates)} .. {max(dates)}" if dates else "-"
    wlabel = "all-time" if window_days is None else f"window {window_days}d"
    lines = [
        "=" * 88,
        f"  EXPECTED-WIN FAILURES  ·  {date}  ·  {wlabel}  ·  {span}",
        "=" * 88,
        f"  {len(rows)} settled loss(es) where our pick leaned on a team that then failed"
        + (f"  ·  team~{team}" if team else ""),
        "",
    ]
    by_label = defaultdict(list)
    for row in rows:
        by_label[row["label"]].append(row)
    keys = [k for k in TEAM_ORDER if k in by_label] + [k for k in by_label if k not in TEAM_ORDER]
    for label in keys:
        sub = sorted(by_label[label], key=lambda r: r["date"], reverse=True)
        lines.append(f"  {label} (expected)")
        lines.append(f"    {'date':10}  {'league':22}  {'match':34}  "
                     f"{'expected to deliver':24}  {'conf':9}  score")
        for r in sub:
            match = f"{r['home']} vs {r['away']}"
            verb = "to win" if label == "Home Win" else "to score"
            expects = f"{r['team']} {verb}"
            lines.append(f"    {r['date']:10}  {r['league'][:22].ljust(22)}  "
                         f"{match[:34].ljust(34)}  {expects[:24].ljust(24)}  "
                         f"{r['confidence'][:9].ljust(9)}  {r['score']}")
        lines.append("")
    return lines


def render(per, by_league, pending, missing, date, bar, min_sample):
    settled = sum(c["w"] + c["l"] + c["p"] for c in per.values())
    total = settled + pending + missing
    lines = [
        "=" * 64,
        f"  CROSS-CHECK AGREED — SETTLED AUDIT  ·  {date}",
        "=" * 64,
        f"  cohort: {settled} settled · {pending} pending · {missing} unmatched  "
        f"(of {total} recorded)",
        "",
    ]
    flagged = []
    keys = ORDER + [k for k in per if k not in ORDER]
    for key in keys:
        rows = []
        for (league, m, s), c in by_league.items():
            if (m, s) != key:
                continue
            rate, decided = _rate(c)
            below = decided >= min_sample and rate < bar
            rows.append((league, c, rate, decided, below))
        if not rows:
            continue
        lines.append(f"  {market_label(*key)}")
        for league, c, rate, decided, below in sorted(rows, key=lambda r: (r[2], -r[3])):
            mark = "  🔴 below bar" if below else ""
            lines.append(f"    {league[:34].ljust(34)}  {c['w']}-{c['l']}  "
                         f"{rate * 100:3.0f}%  n{decided}{mark}")
            if below:
                flagged.append((key, league, c, rate, decided))
        lines.append("")
    if flagged:
        lines.append(f"  🔴 {len(flagged)} agreed league-market(s) below bar:")
        for key, league, c, rate, decided in flagged:
            lines.append(f"     {market_label(*key)} — {league}  "
                         f"({c['w']}-{c['l']}, {rate * 100:.0f}% n{decided})")
    else:
        lines.append("  ✅ no agreed league-market below bar.")
    lines.append("")
    return lines, flagged, settled, total


def render_telegram(flagged, date, settled, total) -> str:
    lines = [f"🔎 Cross-check agreed — audit  ·  {date}", ""]
    lines.append(f"⚠ {len(flagged)} league-market(s) below bar on the agreed cohort:")
    for key, league, c, rate, decided in flagged:
        lines.append(f"  🔴 {market_label(*key)} — {league}  "
                     f"({c['w']}-{c['l']}, {rate * 100:.0f}% n{decided})")
    lines.append("")
    lines.append(f"(agreed cohort: {settled} settled of {total} recorded)")
    return "\n".join(lines)


def main(argv: Optional[List[str]] = None) -> int:
    p = argparse.ArgumentParser(prog="crosscheck_audit", description=__doc__)
    p.add_argument("--agreed", default=str(AGREED_FILE),
                   help="Path to the agreed-cohort file (default crosscheck_agreed.json).")
    p.add_argument("--min-sample", type=int, default=5,
                   help="Decided picks a league needs before it can be flagged (default 5).")
    p.add_argument("--bar", type=float, default=0.50,
                   help="Win-rate below which a league is flagged (default 0.50).")
    p.add_argument("--out", metavar="FILE", help="Write the report here as well as stdout.")
    p.add_argument("--telegram", action="store_true",
                   help="Post the report when something is below bar (silent otherwise).")
    p.add_argument("--telegram-target", choices=["free", "vip", "both"], default="both",
                   help="Which chat(s) the audit goes to (default both).")
    p.add_argument("--all-leagues", action="store_true",
                   help="Scan EVERY league in prediction_history (both metrics) "
                        "instead of the agreed cohort.")
    p.add_argument("--window-days", type=int, default=120,
                   help="Rolling window for --all-leagues (default 120, mirrors the tracker).")
    p.add_argument("--conf-loss-min", type=int, default=2,
                   help="Perfect-tier losses a league needs before it is flagged in "
                        "--all-leagues mode (default 2).")
    p.add_argument("--team-min", type=int, default=4,
                   help="Decided picks a TEAM needs before it can be flagged in "
                        "--all-leagues mode (default 4).")
    p.add_argument("--failures", action="store_true",
                   help="Back-test mode: list every match where our pick leaned on a "
                        "team that then failed to win / to score.")
    p.add_argument("--team", metavar="NAME",
                   help="With --failures, only matches where the subject team "
                        "name contains NAME.")
    p.add_argument("--all-time", action="store_true",
                   help="Ignore --window-days and scan the entire history.")
    args = p.parse_args(list(argv) if argv else None)

    try:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        pass

    date = time.strftime("%Y-%m-%d")
    if args.all_time:
        args.window_days = None

    if args.failures:
        rows = scan_failures(pt.load_history(), date, args.window_days, team=args.team)
        report = "\n".join(render_failures(rows, date, args.window_days, team=args.team)) + "\n"
        print(report, end="")
        if args.out:
            Path(args.out).write_text(report, encoding="utf-8")
            print(f"  report -> {args.out}", file=sys.stderr)
        return 0

    if args.all_leagues:
        below_rows, conf_rows, team_rows = scan_all_leagues(
            pt.load_history(), date, args.window_days,
            team_min=args.team_min, bar=args.bar, conf_loss_min=args.conf_loss_min)
        conf_flagged = [r for r in conf_rows if r[4] >= args.conf_loss_min]
        report = "\n".join(
            render_all_leagues(below_rows, conf_flagged, team_rows, date,
                               args.window_days, args.conf_loss_min)
        ) + "\n"
        print(report, end="")
        if args.out:
            Path(args.out).write_text(report, encoding="utf-8")
            print(f"  report -> {args.out}", file=sys.stderr)
        if args.telegram:
            if not below_rows and not conf_flagged and not team_rows:
                print("  audit: nothing flagged - telegram skipped", file=sys.stderr)
            else:
                from site_crosscheck import _send_telegram
                if _send_telegram(
                    render_telegram_all(below_rows, conf_flagged, team_rows, date, args.window_days),
                    args.telegram_target,
                ):
                    print("  audit digest sent", file=sys.stderr)
                else:
                    print("  ! audit digest NOT sent", file=sys.stderr)
        return 0

    agreed_path = Path(args.agreed)
    if not agreed_path.exists():
        print(f"  no agreed cohort file ({agreed_path}); run site_crosscheck first.",
              file=sys.stderr)
        return 0

    data = json.loads(agreed_path.read_text(encoding="utf-8"))
    recs = data.get("picks") or []
    index = _build_index(pt.load_history())
    per, by_league, pending, missing = run_audit(recs, index, date)
    lines, flagged, settled, total = render(
        per, by_league, pending, missing, date, args.bar, args.min_sample)
    report = "\n".join(lines) + "\n"
    print(report, end="")

    if args.out:
        Path(args.out).write_text(report, encoding="utf-8")
        print(f"  report -> {args.out}", file=sys.stderr)

    if args.telegram:
        if not flagged:
            print("  audit: nothing below bar - telegram skipped", file=sys.stderr)
        else:
            from site_crosscheck import _send_telegram
            if _send_telegram(render_telegram(flagged, date, settled, total),
                              args.telegram_target):
                print("  audit digest sent", file=sys.stderr)
            else:
                print("  ! audit digest NOT sent", file=sys.stderr)

    return 0


if __name__ == "__main__":
    sys.exit(main())
