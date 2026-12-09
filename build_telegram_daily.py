#!/usr/bin/env python3
"""Build the Telegram messages from predictor TELEGRAM markers.

Both messages are the same board -- every fixture, split by market, then by
side within the market (Over vs Under, BTTS Yes vs No, home vs away goal),
then grouped by confidence level, all rendered as monospace tables, with a
yesterday results table split the same way (per-market-side AND per-tier
W-L-P and win rate) and a per-pick list of actual results:

* the free-tier daily message (``build_daily_message``) -- the board under the
  ``📅 Daily Soccer Picks`` title; and
* the VIP board (``build_vip_board``) -- the identical board under the
  ``🏆 VIP BOARD`` title.

Only the header line differs between the two, so the free channel gets the
same clean, concise layout as VIP.
"""

import argparse
import re
import sys
from datetime import datetime

from prediction_tracker import (
    get_yesterday_market_breakdown,
    get_yesterday_pick_results,
)


def extract_marker(text, start, end):
    pattern = re.compile(re.escape(start) + r"(.*?)" + re.escape(end), re.DOTALL)
    match = pattern.search(text or "")
    return match.group(1).strip() if match else ""


def read_telegram_section(path):
    if not path:
        return ""
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            content = f.read()
        extracted = extract_marker(content, "===TELEGRAM_START===", "===TELEGRAM_END===")
        return extracted if extracted else content.strip()
    except OSError:
        return ""


def build_daily_message(date, ou_body, btts_body, hw_body, oo05_body):
    """Free-tier message: the same board as VIP, under the free title.

    The free channel gets the identical market/side/confidence tables plus the
    yesterday record and per-pick detail; only the header line differs.  The
    first line stays ``📅 Daily Soccer Picks · <date>`` because the CI publisher
    (send_daily_telegram) parses it to detect a stale board.
    """
    return build_vip_board(
        date, ou_body, btts_body, hw_body, oo05_body,
        results=get_yesterday_market_breakdown(),
        details=get_yesterday_pick_results(),
        title=f"📅 Daily Soccer Picks · {date}",
    )


_FIXTURE_RE = re.compile(r"^\s*\d+\.\s+(.+?)\s*$")
_LEAGUE_RE = re.compile(r"^\s+League:\s*(.+?)\s*$")
_DATE_RE = re.compile(r"^\s+Date:\s*(\d{4}-\d{2}-\d{2})\s*$")
_PICK_RE = re.compile(
    r"^\s+Pick:\s+(.+?)\s*·\s*(High|Medium|Low)\s+confidence\s+\((\d+(?:\.\d+)?)\%\)\s*"
    r"(?:·\s*(.*))?$"
)
# The value gate appends the live price + model edge to each pick line, e.g.
# "· @1.50 (+3.3% edge)". Captured (not required) so a board built with the gate
# disabled still parses.
_ODDS_RE = re.compile(r"@(\d+(?:\.\d+)?)")
_EDGE_RE = re.compile(r"\+(\d+(?:\.\d+)?)\s*%")
_TIER_ICON = {"Premium": "🔥", "Solid": "✅", "Watchlist": "👀"}
_CONF_GROUPS = (
    ("🟢 HIGH CONFIDENCE", "High"),
    ("🟡 MEDIUM CONFIDENCE", "Medium"),
    ("🔵 LOW CONFIDENCE", "Low"),
)
_MARKETS = ("Over/Under 2.5", "BTTS", "Home Win", "Over 0.5 Team Goal")
_MARKET_TITLES = {
    "Over/Under 2.5": "⚽️ OVER / UNDER 2.5",
    "BTTS": "🎯 BTTS (YES / NO)",
    "Home Win": "🏠 HOME WIN",
    "Over 0.5 Team Goal": "🎯 OVER 0.5 TEAM GOAL",
}
# Side within a market, so Over is never mixed with Under, Yes with No, or the
# home-team goal with the away-team goal.
_VARIANT_ORDER = {
    "Over/Under 2.5": ("Over 2.5", "Under 2.5"),
    "BTTS": ("BTTS Yes", "BTTS No"),
    "Over 0.5 Team Goal": ("Home to Score", "Away to Score"),
    "Home Win": (),
}
_VARIANT_TITLES = {
    "Over 2.5": "⬆️ OVER 2.5",
    "Under 2.5": "⬇️ UNDER 2.5",
    "BTTS Yes": "✅ BTTS YES",
    "BTTS No": "🚫 BTTS NO",
    "Home to Score": "🏠 HOME TO SCORE",
    "Away to Score": "✈️ AWAY TO SCORE",
}

# Expected hit-rate of a leg, taken from our OWN settled tracking. Keyed by
# (market, side/variant, tier) and listing only buckets with a real sample so
# the numbers mean something. It is used to rank and shortlist the day's safest
# legs for accumulators -- it never adds, drops, or changes a pick. To-score is
# by far our most reliable market, so it naturally fills the shortlist; if
# another market earns its way up, it appears automatically.
_BANKER_RATES = {
    ("Over 0.5 Team Goal", "Away to Score", "Premium"): 0.83,
    ("Over 0.5 Team Goal", "Home to Score", "Premium"): 0.82,
    ("Over 0.5 Team Goal", "Home to Score", "Solid"): 0.81,
    ("Over 0.5 Team Goal", "Away to Score", "Solid"): 0.76,
    ("Home Win", "", "Solid"): 0.69,
    ("Home Win", "", "Watchlist"): 0.67,
    ("Over/Under 2.5", "Over 2.5", "Solid"): 0.64,
    ("BTTS", "BTTS Yes", "Solid"): 0.58,
}
_BANKER_MIN_RATE = 0.74   # only genuinely high-hit-rate legs make the shortlist
_BANKER_MAX = 6           # keep the acca shortlist small


def _variant_label(market, pick):
    text = (pick or "").lower()
    if market == "Over/Under 2.5":
        return "Over 2.5" if text.startswith("over") else "Under 2.5"
    if market == "BTTS":
        return "BTTS Yes" if "yes" in text else "BTTS No"
    if market == "Over 0.5 Team Goal":
        return "Away to Score" if "away" in text else "Home to Score"
    return ""


def parse_telegram_section(body, market):
    """Parse a per-market Telegram section into one dict per fixture.

    All four engines emit the same block layout::

          1. Amedspor vs Eyupspor
             League: Turkish Super Lig
             Pick: Home Win · High confidence (90.7%)
             Category:
               • Tier: 🔥 Premium
    """
    picks = []
    current = None
    for raw in (body or "").splitlines():
        line = raw.rstrip()
        fixture = _FIXTURE_RE.match(line)
        if fixture:
            if current:
                picks.append(current)
            current = {
                "fixture": fixture.group(1).strip(),
                "market": market,
                "league": "",
                "date": "",
                "pick": "",
                "label": "",
                "pct": 0.0,
                "tier": "Solid",
                "caution": False,
                "odds": "",
                "edge": "",
            }
            continue
        if current is None:
            continue
        league = _LEAGUE_RE.match(line)
        if league:
            current["league"] = league.group(1).strip()
            continue
        date = _DATE_RE.match(line)
        if date:
            current["date"] = date.group(1)
            continue
        pick = _PICK_RE.match(line)
        if pick:
            current["pick"] = pick.group(1).strip()
            current["label"] = pick.group(2)
            current["pct"] = float(pick.group(3))
            suffix = pick.group(4) or ""
            odd = _ODDS_RE.search(suffix)
            current["odds"] = odd.group(1) if odd else ""
            edge = _EDGE_RE.search(suffix)
            current["edge"] = f"+{edge.group(1)}%" if edge else ""
            continue
        if "• Tier:" in line:
            if "Premium" in line:
                current["tier"] = "Premium"
            elif "Watchlist" in line:
                current["tier"] = "Watchlist"
            else:
                current["tier"] = "Solid"
            continue
        if "weak-ROI" in line or "weak ROI" in line or "Auto-flag" in line:
            current["caution"] = True
    if current:
        picks.append(current)
    return [p for p in picks if p["pick"]]


def _clip(text, width):
    text = str(text)
    return text if len(text) <= width else text[: width - 1] + "…"


def _render_table(rows, headers, caps):
    """Fixed-width, space-aligned table (rendered inside a <pre> block)."""
    clipped = [[_clip(c, caps[i]) for i, c in enumerate(r)] for r in rows]
    widths = [len(h) for h in headers]
    for r in clipped:
        for i, c in enumerate(r):
            widths[i] = max(widths[i], len(c))

    def render(cols):
        return "  ".join(c.ljust(widths[i]) for i, c in enumerate(cols)).rstrip()

    head = render(headers)
    out = [head, "-" * len(head)]
    out.extend(render(r) for r in clipped)
    return out


def _price_cell(pick):
    """Compact "price edge" cell, e.g. ``1.50 +3.3%`` ("" when ungated)."""
    if not pick.get("odds"):
        return ""
    return f"{pick['odds']} {pick['edge']}".strip()


def _render_conf_groups(subset, headers, caps, show_date=False, show_odds=False):
    """HIGH/MEDIUM/LOW blocks (each its own table) for one market or side.

    ``show_date`` adds a Date column; the board sets it only when the picks span
    several days (a multi-day publish window), so a single-day board keeps its
    narrow columns. ``show_odds`` adds the live price + model edge column when
    the value gate attached one.
    """
    lines = []
    for title, label in _CONF_GROUPS:
        group = [p for p in subset if p["label"] == label]
        if not group:
            continue
        group.sort(key=lambda p: (-p["pct"], p["fixture"]))
        lines.append(f"━━━ {title}  ({len(group)}) ━━━")
        rows = []
        for idx, p in enumerate(group, 1):
            # The tier icon lives in the trailing column: emoji occupy two
            # display columns but count as one char, so keeping them last
            # stops the width mismatch from misaligning earlier columns.
            icon = _TIER_ICON.get(p["tier"], "•")
            row = [str(idx), p["fixture"]]
            if show_date:
                row.append(p.get("date", ""))
            row.append(p["league"])
            if show_odds:
                row.append(_price_cell(p))
            row += [f"{p['pct']:.1f}%", icon + ("⚠" if p["caution"] else "")]
            rows.append(row)
        lines.extend(_render_table(rows, headers, caps))
        lines.append("")
    return lines


def build_banker_section(picks):
    """The day's highest-hit-rate legs, for building accumulators.

    Ranked by our own settled hit-rate for that market / side / tier
    ([`_BANKER_RATES`]), then by the pick's own confidence. Only legs at or
    above ``_BANKER_MIN_RATE`` are listed and the list is capped at
    ``_BANKER_MAX`` so it stays a shortlist, not another full board. Advisory
    only: it never adds, drops, or changes a pick.
    """
    rows = []
    for p in picks:
        variant = _variant_label(p["market"], p["pick"])
        est = _BANKER_RATES.get((p["market"], variant, p["tier"]))
        if est is None or est < _BANKER_MIN_RATE:
            continue
        label = variant or p["market"]
        rows.append((est, p["pct"], p["fixture"], label))
    if not rows:
        return []
    rows.sort(key=lambda r: (-r[0], -r[1], r[2]))
    rows = rows[:_BANKER_MAX]
    table = [
        [str(i), fixture, label, f"{pct:.1f}%", f"{est * 100:.0f}%"]
        for i, (est, pct, fixture, label) in enumerate(rows, 1)
    ]
    lines = [
        "═══════════════════════════",
        f"🏦 ACCA BANKERS · highest hit-rate legs  ({len(table)})",
        "═══════════════════════════",
    ]
    lines.extend(_render_table(table, ["#", "Match", "Market / Side", "Conf", "Est"],
                               [2, 30, 16, 6, 4]))
    lines.append("")
    lines.append("Est = our settled hit-rate for that market/side/tier · build a treble from 3")
    lines.append("")
    return lines


def _format_win_rate(wins, losses):
    decided = wins + losses
    return "-" if not decided else f"{100.0 * wins / decided:.1f}%"


def _render_results_block(rows):
    """Yesterday's record per market side AND confidence tier.

    Each side is broken down by tier (Premium/Solid/Watchlist) so the results
    read the same way the tips are grouped, with an ALL subtotal whenever a
    side spans more than one tier.  Emoji stay out of the rows (only the block
    header uses them): an emoji occupies two display columns but counts as one
    character, which would break the alignment of the fixed-width table.
    """
    if not rows:
        return ["— no settled picks yesterday", ""]

    headers = ["Market / Side", "Tier", "Tot", "W", "L", "P", "Pend", "Win%"]
    caps = [14, 9, 4, 3, 3, 3, 4, 6]

    def cells(label, tier, wins, losses, pushes, pending):
        return [
            label, tier, str(wins + losses + pushes + pending), str(wins),
            str(losses), str(pushes), str(pending),
            _format_win_rate(wins, losses),
        ]

    table = []
    total = [0, 0, 0, 0]  # wins, losses, pushes, pending
    index = 0
    while index < len(rows):
        label = rows[index]["label"]
        group = []
        while index < len(rows) and rows[index]["label"] == label:
            group.append(rows[index])
            index += 1
        for row in group:
            table.append(cells(
                label, row.get("tier", ""),
                row["wins"], row["losses"], row["pushes"], row["pending"],
            ))
        if len(group) > 1:
            w = sum(r["wins"] for r in group)
            l = sum(r["losses"] for r in group)
            p = sum(r["pushes"] for r in group)
            pending = sum(r["pending"] for r in group)
            table.append(cells(label, "ALL", w, l, p, pending))
        else:
            w, l = group[0]["wins"], group[0]["losses"]
            p, pending = group[0]["pushes"], group[0]["pending"]
        total[0] += w
        total[1] += l
        total[2] += p
        total[3] += pending

    table.append(cells("TOTAL", "", total[0], total[1], total[2], total[3]))

    lines = _render_table(table, headers, caps)
    lines.append("")
    lines.append("Tot = picks · W-L-P = win-loss-push (void) · Pend awaits settlement · Win% = W/(W+L)")
    lines.append("")
    return lines


def _render_results_detail(rows):
    """One line per pick: market side, league, match, result and final score.

    The summary table above says *how many* won; this says *which* picks and
    with what score, naming the league so a failing league is identified.  A
    trailing ⚠ marks a pick whose league keeps failing (auto-blocked on that
    market).  Emoji stay out of the middle rows (only the block headers and the
    final flag column use them) so the fixed-width table stays aligned; the
    result is spelled out instead.  Rows arrive grouped by market side,
    matching the summary.
    """
    if not rows:
        return []

    headers = ["Market / Side", "Match", "League", "Result", "Score", "Flag"]
    caps = [14, 26, 16, 8, 6, 4]
    words = {"win": "Win", "loss": "Loss", "push": "Push", "pending": "Pending"}
    table = [
        [
            row["label"],
            row["match"],
            row.get("league", ""),
            words.get(row["result"], row["result"]),
            row["score"],
            "⚠" if row.get("flag") else "",
        ]
        for row in rows
    ]
    lines = _render_table(table, headers, caps)
    lines.append("")
    lines.append("⚠ = league keeps failing (auto-blocked on that market)")
    lines.append("")
    return lines


def build_yesterday_sections(results=None, details=None):
    """Yesterday's summary table and per-pick detail, as one shared block.

    Used by the daily board (``build_vip_board``) and the mid-day results
    report so both render yesterday's record in the same monospace layout:
    ``results`` is the ``(date, rows)`` tuple from
    ``get_yesterday_market_breakdown()`` (W-L-P per market side and tier),
    ``details`` the ``(date, rows)`` tuple from ``get_yesterday_pick_results()``
    (one line per pick with its final score).
    """
    lines = []
    if results is not None:
        results_date, results_rows = results
        lines.append("═══════════════════════════")
        lines.append(f"📊 YESTERDAY · {results_date}")
        lines.append("═══════════════════════════")
        lines.extend(_render_results_block(results_rows))

    if details is not None:
        details_date, detail_rows = details
        if detail_rows:
            lines.append("═══════════════════════════")
            lines.append(f"📋 YESTERDAY PICKS · {details_date}")
            lines.append("═══════════════════════════")
            lines.extend(_render_results_detail(detail_rows))
    return lines


def build_vip_board(date, ou_body, btts_body, hw_body, oo05_body, results=None,
                    details=None, title=None):
    """Every fixture, split by market, then by side, then by confidence level.

    Markets are never blended, and neither are the sides inside a market:
    Over is listed apart from Under, BTTS Yes apart from BTTS No, and the
    home-team goal apart from the away-team goal.

    Pass ``results`` (the ``(yesterday_date, rows)`` tuple from
    ``prediction_tracker.get_yesterday_market_breakdown()``) to prepend a
    yesterday block that splits the record the same way -- by side, then by
    confidence tier; when omitted the board is today's picks only.

    Pass ``details`` (the ``(yesterday_date, rows)`` tuple from
    ``prediction_tracker.get_yesterday_pick_results()``) to add a per-pick
    list under the summary table showing each pick's actual result and score.

    ``title`` overrides the header line so the same board can be published
    under a different name (e.g. the free channel); it defaults to VIP.
    """
    picks = []
    picks += parse_telegram_section(ou_body, "Over/Under 2.5")
    picks += parse_telegram_section(btts_body, "BTTS")
    picks += parse_telegram_section(hw_body, "Home Win")
    picks += parse_telegram_section(oo05_body, "Over 0.5 Team Goal")

    counts = {}
    for p in picks:
        counts[p["market"]] = counts.get(p["market"], 0) + 1

    # A multi-day publish window (see the engines' --publish-days) shows more
    # than one fixture date, so add a Date column and state the window.
    dates = sorted({p["date"] for p in picks if p["date"]})
    show_date = len(dates) > 1

    lines = [
        title or f"🏆 VIP BOARD · {date}",
        "Every fixture, split by market and side, grouped by confidence.",
        "",
        "📊 " + " · ".join(f"{m} {counts.get(m, 0)}" for m in _MARKETS),
        f"   Total: {len(picks)} picks",
    ]
    if show_date:
        lines.append(f"   Window: {dates[0]} → {dates[-1]}")
    lines += [
        "",
        "Tier: 🔥 Premium · ✅ Solid · 👀 Watchlist    ⚠ weak-ROI caution",
        "",
    ]

    lines.extend(build_banker_section(picks))

    lines.extend(build_yesterday_sections(results=results, details=details))

    # The pick itself is dropped from the table: the market, side and
    # confidence headers already state it, so the columns stay narrow. The
    # Date column appears only on multi-day boards. The Odds column ("price
    # edge", e.g. "1.50 +3.3%") appears only when the value gate priced the
    # picks, so an ungated board keeps its old width.
    show_odds = any(p.get("odds") for p in picks)
    if show_date:
        headers = ["#", "Match", "Date", "League", "Odds", "Conf", "Tier"]
        caps = [3, 26, 10, 18, 11, 7, 4]
    elif show_odds:
        headers = ["#", "Match", "League", "Odds", "Conf", "Tier"]
        caps = [3, 30, 18, 11, 7, 4]
    else:
        headers = ["#", "Match", "League", "Conf", "Tier"]
        caps = [3, 32, 20, 7, 4]

    for market in _MARKETS:
        market_picks = [p for p in picks if p["market"] == market]
        lines.append("═══════════════════════════")
        lines.append(f"{_MARKET_TITLES[market]}  ({len(market_picks)})")
        lines.append("═══════════════════════════")
        if not market_picks:
            lines.append("— none")
            lines.append("")
            continue

        variants = _VARIANT_ORDER.get(market, ())
        if not variants:
            lines.extend(_render_conf_groups(market_picks, headers, caps, show_date, show_odds))
            continue

        for variant in variants:
            subset = [p for p in market_picks if _variant_label(market, p["pick"]) == variant]
            if not subset:
                continue
            lines.append(f"── {_VARIANT_TITLES[variant]}  ({len(subset)}) ──")
            lines.extend(_render_conf_groups(subset, headers, caps, show_date, show_odds))

    lines.append("───────────")
    lines.append("Info only · gamble responsibly")
    return "\n".join(lines).strip()


def split_pre_chunks(body, limit=3500):
    """Split a plain-text body into <=limit pieces on line boundaries.

    Used by the senders to wrap each piece in its own <pre> block so a
    multi-chunk monospace table stays aligned and valid HTML.
    """
    chunks = []
    current = []
    size = 0
    for line in (body or "").split("\n"):
        add = len(line) + 1
        if current and size + add > limit:
            chunks.append("\n".join(current))
            current = []
            size = 0
        current.append(line)
        size += add
    if current:
        chunks.append("\n".join(current))
    return chunks or [""]


def main():
    parser = argparse.ArgumentParser(description="Build compact Telegram daily message")
    parser.add_argument("--date", default=datetime.now().strftime("%Y-%m-%d"))
    parser.add_argument("--ou-output", default="ou_telegram.txt")
    parser.add_argument("--btts-output", default="btts_telegram.txt")
    parser.add_argument("--hw-output", default="hw_telegram.txt")
    parser.add_argument("--oo05-output", default="oo05_telegram.txt")
    parser.add_argument("--out", default="telegram_daily.txt")
    args = parser.parse_args()

    ou = read_telegram_section(args.ou_output)
    btts = read_telegram_section(args.btts_output)
    hw = read_telegram_section(args.hw_output)
    oo05 = read_telegram_section(args.oo05_output)
    message = build_daily_message(args.date, ou, btts, hw, oo05)

    with open(args.out, "w", encoding="utf-8") as f:
        f.write(message)
        f.write("\n")

    try:
        sys.stdout.reconfigure(encoding="utf-8")
    except (AttributeError, OSError):
        pass
    print(message)
    return 0


if __name__ == "__main__":
    sys.exit(main())
