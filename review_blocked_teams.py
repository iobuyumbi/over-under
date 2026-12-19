#!/usr/bin/env python3
"""Blocked-teams review: did our home-win blocks make the right call?

Reads the recorded caution history — blocked clubs that WOULD have been picks,
settled against real results — and, per club, reports W-D-L and the home-win
rate. A club is flagged for RELEASE once it has won at least 55% of its settled
blocked fixtures (minimum 3 settled): that is the "behaving prisoner" whose
block is now costing us wins. Such a club is released from blacklist.json
automatically, so the block corrects itself without a hand edit.

Auto-release on purpose: this DOES edit blacklist.json. Pass --dry-run to only
report (nothing is released), which is handy before trusting a new threshold.

Usage:
    python review_blocked_teams.py
    python review_blocked_teams.py --dry-run
    python review_blocked_teams.py --min-settled 2 --min-win-rate 0.6
"""

import argparse
from collections import defaultdict
from datetime import datetime

from prediction_tracker import (
    load_caution_history,
    BLOCKED_HOME_WIN_TEAMS,
    unblock_home_win_team,
    home_win_block_dates,
)

# A blocked club is releasable once it wins this share of its settled blocked
# fixtures, over at least this many settled fixtures (so one lucky win does not
# release anyone). 55% is deliberately above the 50% coin-flip average: we only
# free a club once it is genuinely winning as a favourite, not merely breaking even.
RELEASE_MIN_SETTLED = 3
RELEASE_MIN_WIN_RATE = 0.55


def _parse_score(score):
    """Return (home_goals, away_goals) from '3-3', else None."""
    if not score:
        return None
    parts = str(score).replace("–", "-").split("-")
    if len(parts) != 2:
        return None
    try:
        return int(parts[0].strip()), int(parts[1].strip())
    except ValueError:
        return None


def summarize_blocked_teams(history=None, min_settled=RELEASE_MIN_SETTLED,
                            min_win_rate=RELEASE_MIN_WIN_RATE, block_dates=None):
    """Aggregate the caution (blocked-club) history per club.

    ``block_dates`` maps a lowercased club name/alias to the date it was blocked
    (None for a hand-curated block). When a club carries a block date, only its
    fixtures from that date on are counted, so a club that was released and then
    re-blocked has to prove itself again rather than riding old wins.

    Returns a list of dicts, releasable clubs first, each with:
    name, settled, wins, draws, losses, pending, win_rate, release_candidate.
    Draws are recovered from the final score (a draw is a home-win loss, so the
    raw result alone cannot distinguish it from a defeat).
    """
    history = load_caution_history() if history is None else history
    block_dates = block_dates or {}
    stats = defaultdict(
        lambda: {"settled": 0, "wins": 0, "draws": 0, "losses": 0, "pending": 0}
    )

    for pick in history.get("caution", []):
        club = (pick.get("home_team") or "").strip()
        if not club:
            continue
        # A dated (auto) block only counts fixtures from its block date onward.
        blocked_on = block_dates.get(club.lower())
        pick_date = str(pick.get("date", ""))[:10]
        if blocked_on and pick_date and pick_date < blocked_on:
            continue
        row = stats[club]
        result = (pick.get("result") or "pending").lower()
        if result == "pending":
            row["pending"] += 1
            continue
        if result not in ("win", "loss"):
            continue  # void / postponed — not a settled bet
        row["settled"] += 1
        if result == "win":
            row["wins"] += 1
        else:
            goals = _parse_score(pick.get("final_score"))
            if goals and goals[0] == goals[1]:
                row["draws"] += 1
            else:
                row["losses"] += 1

    out = []
    for club, row in stats.items():
        settled = row["settled"]
        win_rate = (row["wins"] / settled) if settled else None
        out.append({
            "name": club,
            "settled": settled,
            "wins": row["wins"],
            "draws": row["draws"],
            "losses": row["losses"],
            "pending": row["pending"],
            "win_rate": win_rate,
            "release_candidate": bool(
                settled >= min_settled
                and win_rate is not None
                and win_rate >= min_win_rate
            ),
        })

    out.sort(key=lambda r: (
        not r["release_candidate"],
        -(r["win_rate"] or 0.0),
        r["name"].lower(),
    ))
    return out


def _blocked_entries():
    """(name, aliases) pairs from the home-win blocklist (names are lowercased)."""
    entries = []
    for entry in BLOCKED_HOME_WIN_TEAMS:
        name = (entry.get("name") or "").strip()
        aliases = [a.strip() for a in (entry.get("aliases") or []) if a.strip()]
        if name:
            entries.append((name, aliases))
    return entries


def build_review(rows, min_settled=RELEASE_MIN_SETTLED,
                 min_win_rate=RELEASE_MIN_WIN_RATE, today=None, dry_run=False):
    """Render the plain-text review from summarised rows."""
    today = today or datetime.now().strftime("%Y-%m-%d")
    lines = []
    lines.append("=" * 68)
    lines.append(f" BLOCKED TEAMS REVIEW  ·  home win  ·  {today}")
    lines.append("=" * 68)
    lines.append(" Source: caution_history.json (blocked clubs that would have been picks)")
    lines.append("")

    if not rows:
        lines.append(" No blocked club has been recorded as a would-be pick yet.")
        lines.append("")
    else:
        header = f" {'Club':<26}{'Settled':>8}{'W':>4}{'D':>4}{'L':>4}{'Pend':>6}{'HomeWin%':>10}   Verdict"
        lines.append(header)
        lines.append(" " + "-" * (len(header) - 1))
        for row in rows:
            if row.get("released"):
                verdict = "RELEASED"
            elif row["release_candidate"] and dry_run:
                verdict = "release? (dry-run)"
            elif row["release_candidate"]:
                verdict = "release?"
            elif row["settled"] < min_settled and row["win_rate"] is not None:
                verdict = "keep (thin)"
            elif row["win_rate"] is None:
                verdict = "no result yet"
            else:
                verdict = "keep blocked"
            rate = "-" if row["win_rate"] is None else f"{row['win_rate'] * 100:.0f}%"
            lines.append(
                f" {row['name']:<26}{row['settled']:>8}{row['wins']:>4}"
                f"{row['draws']:>4}{row['losses']:>4}{row['pending']:>6}"
                f"{rate:>10}   {verdict}"
            )
        lines.append("")

    candidates = [r for r in rows if r["release_candidate"]]
    lines.append(
        f" RELEASE CANDIDATES (won >= {min_win_rate * 100:.0f}% over >= {min_settled} settled):"
    )
    if candidates:
        for row in candidates:
            tag = "RELEASED" if row.get("released") else (
                "would release (dry-run)" if dry_run else "release failed"
            )
            lines.append(
                f"   -> {row['name']}  ({row['wins']}W-{row['draws']}D-{row['losses']}L, "
                f"{row['win_rate'] * 100:.0f}% home-win)  [{tag}]"
            )
    else:
        lines.append("   none — every blocked club is still drawing/losing as a favourite.")
    lines.append("")

    with_data = {r["name"].lower() for r in rows}
    waiting = []
    for name, aliases in _blocked_entries():
        keys = {name.lower()} | {a.lower() for a in aliases}
        if not (keys & with_data):
            waiting.append(name.title())
    lines.append(f" BLOCKED CLUBS WITH NO SETTLED DATA YET ({len(waiting)}):")
    if waiting:
        lines.append("   " + ", ".join(waiting))
    else:
        lines.append("   none — every blocked club has been reviewed.")
    lines.append("")
    if dry_run:
        lines.append(" Dry run: nothing was released. Re-run without --dry-run to release.")
    else:
        lines.append(" Auto-release is on: any club at the bar above was freed from blocklist.json.")
    return "\n".join(lines)


def main(argv=None):
    parser = argparse.ArgumentParser(description="Review blocked home-win clubs.")
    parser.add_argument("--min-settled", type=int, default=RELEASE_MIN_SETTLED,
                        help="settled blocked fixtures before a club can be released")
    parser.add_argument("--min-win-rate", type=float, default=RELEASE_MIN_WIN_RATE,
                        help="home-win rate that marks a blocked club as releasable")
    parser.add_argument("--dry-run", action="store_true",
                        help="report only; do not release any club from blacklist.json")
    args = parser.parse_args(argv)

    try:
        history = load_caution_history()
    except RuntimeError as exc:
        print(f"Cannot review blocked teams: {exc}")
        return 1

    rows = summarize_blocked_teams(
        history,
        min_settled=args.min_settled,
        min_win_rate=args.min_win_rate,
        block_dates=home_win_block_dates(),
    )

    released = []
    if not args.dry_run:
        for row in rows:
            if row["release_candidate"] and unblock_home_win_team(row["name"]):
                row["released"] = True
                released.append(row["name"])

    print(build_review(
        rows, min_settled=args.min_settled, min_win_rate=args.min_win_rate,
        dry_run=args.dry_run,
    ))
    for name in released:
        print(f"[RELEASE] home-win block lifted for {name}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
