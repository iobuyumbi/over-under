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

Usage:
  python crosscheck_audit.py
  python crosscheck_audit.py --telegram
  python crosscheck_audit.py --min-sample 5 --bar 0.50 --out crosscheck_audit.txt
"""

from __future__ import annotations

import argparse
import difflib
import json
import sys
import time
from collections import defaultdict
from pathlib import Path
from typing import Dict, List, Optional, Tuple

import prediction_tracker as pt
import statarea_compare as sa

AGREED_FILE = Path("crosscheck_agreed.json")
SETTLED = frozenset({"win", "loss", "push"})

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
    args = p.parse_args(list(argv) if argv else None)

    try:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        pass

    date = time.strftime("%Y-%m-%d")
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
