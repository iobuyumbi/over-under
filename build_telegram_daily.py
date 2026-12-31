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

from config import (
    ELITE_MIN_PROB_SINCE,
    SURE_Q4_MIN_PROB,
    SURE_BB_HW_MIN_PROB,
)

from prediction_tracker import (
    get_yesterday_market_breakdown,
    get_yesterday_pick_results,
    load_caution_history,
    load_history,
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


# An engine with no picks writes this placeholder; treat it as "no body" so a
# headline Soccerbase section merges cleanly with the world-league section.
_EMPTY_SECTION = "— none"


def join_sections(*bodies):
    """Concatenate per-market bodies (e.g. the Soccerbase pass + world pass).

    Both passes emit the same block layout, and the board re-numbers picks as
    it renders, so the two bodies can simply be joined.
    """
    parts = [
        b.strip() for b in bodies
        if b and b.strip() and b.strip() != _EMPTY_SECTION
    ]
    return "\n".join(parts)


def world_section_name(base_name):
    """World-league counterpart of a section filename.

    ``ou_telegram.txt`` -> ``ou_telegram_world.txt``: the section the
    SOCCER_SOURCE=flashscore pass writes.  Mirrors scraping.world_telegram_name
    (which the engines use to name their output) so the senders, which rebuild
    the board from the per-market section files, pick the world pass up too.
    """
    stem, dot, ext = base_name.partition(".")
    return f"{stem}_world{dot}{ext}"


def build_daily_message(date, ou_body, btts_body, hw_body, oo05_body,
                        bb_hw_body="", bb_q4_body=""):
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
        bb_hw_body=bb_hw_body,
        bb_q4_body=bb_q4_body,
    )


_FIXTURE_RE = re.compile(r"^\s*\d+\.\s+(.+?)\s*$")
# Bankers live in their own 💷 lane (headline + one un-numbered line per club).
# They carry a League:/Date: line but no Pick: line, so parse_telegram_section
# must still treat each as a fixture boundary -- otherwise their League: line
# bleeds into the last real pick above them and the board shows the wrong
# league for that pick.
_BANKER_FIXTURE_RE = re.compile(r"^\s*💷\s+(.+?)\s*$")
_LEAGUE_RE = re.compile(r"^\s+League:\s*(.+?)\s*$")
_DATE_RE = re.compile(r"^\s+Date:\s*(\d{4}-\d{2}-\d{2})\s*$")
_PICK_RE = re.compile(
    r"^\s+Pick:\s+(.+?)\s*·\s*(High|Medium|Low)\s+confidence\s+\((\d+(?:\.\d+)?)\%\)\s*$"
)
_TIER_ICON = {"Premium": "🔥", "Elite": "🎯", "Solid": "✅", "Watchlist": "👀"}
_TIER_LEGEND = ("Tier: 🔥 Premium · 🎯 Elite · ✅ Solid · 👀 Watchlist"
                "    ⚠ weak-ROI caution")

# win / loss / push bucket index for an Elite record row; anything else counts
# as still pending.
_RESULT_INDEX = {"win": 0, "loss": 1, "push": 2}

# The Elite lanes ("strict 90%+ / 100% scenario") across the football markets.
# They are recorded separately in caution_history.json; listing the keys here
# lets the combined Elite slate report the lanes' running record in one place.
_ELITE_LANES = (
    "elite", "oo05_elite", "under_elite", "over_elite",
    "btts_yes_elite", "btts_no_elite",
)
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
        fixture = _FIXTURE_RE.match(line) or _BANKER_FIXTURE_RE.match(line)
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
            continue
        if "• Tier:" in line:
            if "Premium" in line:
                current["tier"] = "Premium"
            elif "Elite" in line:
                # The Elite lanes (🎯 Elite (90%+ scenario) / (100% scenario))
                # used to fall through to "Solid", so an Elite pick was
                # published wearing a ✅ Solid badge. Give it its own tier.
                current["tier"] = "Elite"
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


def _render_conf_groups(subset, headers, caps, show_date=False):
    """HIGH/MEDIUM/LOW blocks (each its own table) for one market or side.

    ``show_date`` adds a Date column; the board sets it only when the picks span
    several days (a multi-day publish window), so a single-day board keeps its
    narrow columns.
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
            row += [p["league"], f"{p['pct']:.1f}%", icon + ("⚠" if p["caution"] else "")]
            rows.append(row)
        lines.extend(_render_table(rows, headers, caps))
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


def _elite_record():
    """Combined W-L-P of every Elite lane, overall and since the floor.

    Returns ``{"all": [w, l, p, pending], "since": [...]}`` -- the "since"
    bucket only counts picks recorded on/after ``ELITE_MIN_PROB_SINCE``, i.e.
    the ones actually gated on the 90% floor.  Returns ``None`` if the store is
    unreadable so the slate can simply drop the line.
    """
    try:
        history = load_caution_history()
    except Exception:
        return None
    buckets = {"all": [0, 0, 0, 0], "since": [0, 0, 0, 0]}  # w, l, p, pending
    for lane in _ELITE_LANES:
        for row in history.get(lane, []):
            idx = _RESULT_INDEX.get(row.get("result"), 3)
            buckets["all"][idx] += 1
            if str(row.get("recorded_at", "")) >= ELITE_MIN_PROB_SINCE:
                buckets["since"][idx] += 1
    return buckets


def _fmt_elite_record(bucket):
    win, loss, push, pending = bucket
    decided = win + loss + push
    rate = f"{win / decided * 100:.1f}%" if decided else "n/a"
    return f"W{win} L{loss} P{push} ({decided} settled · {rate} · {pending} pend)"


def render_elite_section(elite_picks, show_date=False):
    """The combined Elite slate: every 90%+/100% lane pick in one list.

    The per-market tables already show these picks inside their own market, so
    this is a convenience view -- the one place a reader can see the whole Elite
    output at a glance (the "acca sheet") plus how the lanes are running.
    """
    lines = [
        "═══════════════════════════",
        f"🎯 ELITE PICKS · COMBINED  ({len(elite_picks)})",
        "═══════════════════════════",
    ]
    record = _elite_record()
    if record:
        if sum(record["since"]) == 0:
            lines.append("📈 Since the 90% floor: no gated pick recorded yet")
        else:
            lines.append("📈 Since the 90% floor: "
                         + _fmt_elite_record(record["since"]))
        lines.append("📈 All-time (incl. pre-floor): "
                     + _fmt_elite_record(record["all"]))
    lines.append("Every pick below is probability-gated on the strict 90%+ floor.")
    lines.append("")
    if not elite_picks:
        lines.append("— none qualify today")
        lines.append("")
        return lines

    if show_date:
        headers = ["#", "Match", "Date", "League", "Market", "Pick", "Prob"]
        caps = [3, 26, 10, 16, 14, 15, 6]
    else:
        headers = ["#", "Match", "League", "Market", "Pick", "Prob"]
        caps = [3, 30, 18, 14, 15, 6]

    rows = []
    for i, p in enumerate(sorted(elite_picks, key=lambda x: -x["pct"]), 1):
        market = _variant_label(p["market"], p["pick"]) or p["market"]
        row = [str(i), p["fixture"]]
        if show_date:
            row.append(p["date"])
        row += [p["league"], market, p["pick"], f"{p['pct']:.1f}%"]
        rows.append(row)
    lines.extend(_render_table(rows, headers, caps))
    lines.append("")
    return lines


# Basketball engines emit one pick per line in a compact, fixed layout:
#   <match> · Q4U <line> · <prob>%           (4th-quarter under)
#   <match> · BB-HW · <prob>% · <date>       (home win)
# Parsing them back out lets the SURE block select the proven high-probability
# bands without threading structured pick data through the board assembly.
_BB_Q4_LINE_RE = re.compile(
    r"^(?P<match>.+?)\s·\sQ4U\s(?P<line>\d+(?:\.\d+)?)\s·\s(?P<prob>\d+(?:\.\d+)?)%\s*$"
)
_BB_HW_LINE_RE = re.compile(
    r"^(?P<match>.+?)\s·\sBB-HW\s·\s(?P<prob>\d+(?:\.\d+)?)%\s·\s(?P<date>\d{4}-\d{2}-\d{2})\s*$"
)


def parse_bball_pick_lines(body, market):
    """Pull one pick per line out of a basketball engine's section.

    ``market`` is "Q4" or "HW"; returns dicts with the match, market, line
    (Q4 only), probability and date.
    """
    picks = []
    for raw in (body or "").splitlines():
        line = raw.strip()
        if not line:
            continue
        if market == "Q4":
            m = _BB_Q4_LINE_RE.match(line)
            if not m:
                continue
            picks.append({
                "match": m.group("match").strip(),
                "market": "Q4",
                "line": float(m.group("line")),
                "prob": float(m.group("prob")),
                "date": "",
            })
        else:
            m = _BB_HW_LINE_RE.match(line)
            if not m:
                continue
            picks.append({
                "match": m.group("match").strip(),
                "market": "HW",
                "line": None,
                "prob": float(m.group("prob")),
                "date": m.group("date"),
            })
    return picks


def select_sure_picks(bb_q4_body, bb_hw_body):
    """Picks that clear a proven near-100% band.

    BB Q4 Under at >= ``SURE_Q4_MIN_PROB`` and BB Home Win at
    >= ``SURE_BB_HW_MIN_PROB`` (see config) -- the bands the settled history
    has not been losing.
    """
    sure = []
    for p in parse_bball_pick_lines(bb_q4_body, "Q4"):
        if p["prob"] >= SURE_Q4_MIN_PROB * 100:
            sure.append(p)
    for p in parse_bball_pick_lines(bb_hw_body, "HW"):
        if p["prob"] >= SURE_BB_HW_MIN_PROB * 100:
            sure.append(p)
    return sorted(sure, key=lambda p: (-p["prob"], p["match"]))


def _sure_band_record():
    """Settled W-L of the two SURE bands, from the full prediction history.

    Returns a dict keyed ``q4`` / ``hw`` with ``[wins, losses]``, or ``{}`` when
    the store is unreadable so the header can drop the line.
    """
    try:
        history = load_history()
    except Exception:
        return {}
    out = {"q4": [0, 0], "hw": [0, 0]}
    for row in history.get("bb_q4_under", []):
        prob = row.get("prob")
        if prob is None or prob < SURE_Q4_MIN_PROB * 100:
            continue
        if row.get("result") == "win":
            out["q4"][0] += 1
        elif row.get("result") == "loss":
            out["q4"][1] += 1
    for row in history.get("bb_home_win", []):
        prob = row.get("prob")
        if prob is None or prob < SURE_BB_HW_MIN_PROB * 100:
            continue
        if row.get("result") == "win":
            out["hw"][0] += 1
        elif row.get("result") == "loss":
            out["hw"][1] += 1
    return out


def _fmt_band(name, record):
    win, loss = record
    decided = win + loss
    rate = f"{win / decided * 100:.1f}%" if decided else "n/a"
    return f"{name} → {win}–{loss} ({rate})"


def render_sure_section(bb_q4_body, bb_hw_body):
    """The SURE slate: only picks from the settled near-100% bands.

    Rendered at the very top of the board so the closest thing to a 100% mark
    is the first thing a reader sees, with each band's running record stated.
    """
    picks = select_sure_picks(bb_q4_body, bb_hw_body)
    lines = [
        "═══════════════════════════",
        f"💎 SURE PICKS · 100% BAND  ({len(picks)})",
        "═══════════════════════════",
    ]
    record = _sure_band_record()
    if record:
        lines.append("📈 Proven bands: "
                     + _fmt_band(f"Q4 Under ≥{SURE_Q4_MIN_PROB:.0%}",
                                 record.get("q4", [0, 0]))
                     + " · "
                     + _fmt_band(f"BB Home Win ≥{SURE_BB_HW_MIN_PROB:.0%}",
                                 record.get("hw", [0, 0])))
    lines.append("Only picks whose (market, probability) band has not been losing.")
    lines.append("")
    if not picks:
        lines.append("— none qualify today")
        lines.append("")
        return lines

    headers = ["#", "Pick", "Market", "Line", "Prob"]
    caps = [3, 34, 12, 6, 6]
    rows = []
    for i, p in enumerate(picks, 1):
        if p["market"] == "Q4":
            market, line = "Q4 Under", f"{p['line']:.0f}"
        else:
            market, line = "BB Home Win", "-"
        rows.append([str(i), p["match"], market, line, f"{p['prob']:.1f}%"])
    lines.extend(_render_table(rows, headers, caps))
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
                    details=None, title=None, bb_hw_body="", bb_q4_body=""):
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

    ``bb_hw_body`` / ``bb_q4_body`` are the two basketball engines' Telegram
    sections (``bb_hw_telegram.txt`` / ``bb_q4_telegram.txt``).  They come
    pre-grouped by tier and use a different column layout from the soccer
    markets, so they are appended verbatim under their own labelled blocks
    instead of being re-tabulated.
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
        _TIER_LEGEND,
        "",
    ]

    lines.extend(render_sure_section(bb_q4_body, bb_hw_body))

    elite_picks = [p for p in picks if p["tier"] == "Elite"]
    lines.extend(render_elite_section(elite_picks, show_date))

    lines.extend(build_yesterday_sections(results=results, details=details))

    # The pick itself is dropped from the table: the market, side and
    # confidence headers already state it, so the columns stay narrow. The
    # Date column appears only on multi-day boards.
    if show_date:
        headers = ["#", "Match", "Date", "League", "Conf", "Tier"]
        caps = [3, 26, 10, 18, 7, 4]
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
            lines.extend(_render_conf_groups(market_picks, headers, caps, show_date))
            continue

        for variant in variants:
            subset = [p for p in market_picks if _variant_label(market, p["pick"]) == variant]
            if not subset:
                continue
            lines.append(f"── {_VARIANT_TITLES[variant]}  ({len(subset)}) ──")
            lines.extend(_render_conf_groups(subset, headers, caps, show_date))

    if bb_hw_body or bb_q4_body:
        lines.append("═══════════════════════════")
        lines.append("🏀 BASKETBALL")
        lines.append("═══════════════════════════")
        lines.extend(_render_bball_section("🏠 HOME WIN", bb_hw_body))
        lines.extend(_render_bball_section("🎯 4TH QUARTER UNDER", bb_q4_body))

    lines.append("───────────")
    lines.append("Info only · gamble responsibly")
    return "\n".join(lines).strip()


def _render_bball_section(title, body):
    """One basketball engine's tier-grouped section, embedded verbatim.

    The engines emit their own compact, tier-grouped lines (one pick per line),
    so this just labels the block and drops the pre-formatted rows in as-is --
    no re-parsing into the soccer market/side tables.
    """
    text = (body or "").strip()
    lines = [f"── {title} ──"]
    lines.extend(text.splitlines() if text else ["— none"])
    lines.append("")
    return lines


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
    parser.add_argument("--bb-hw-output", default="bb_hw_telegram.txt")
    parser.add_argument("--bb-q4-output", default="bb_q4_telegram.txt")
    # World-league pass (SOCCER_SOURCE=flashscore): same markets, worldwide
    # leagues Soccerbase omits.  Merged into the matching market section.
    parser.add_argument("--ou-world-output", default="ou_telegram_world.txt")
    parser.add_argument("--btts-world-output", default="btts_telegram_world.txt")
    parser.add_argument("--hw-world-output", default="hw_telegram_world.txt")
    parser.add_argument("--oo05-world-output", default="oo05_telegram_world.txt")
    parser.add_argument("--out", default="telegram_daily.txt")
    args = parser.parse_args()

    ou = join_sections(read_telegram_section(args.ou_output),
                       read_telegram_section(args.ou_world_output))
    btts = join_sections(read_telegram_section(args.btts_output),
                         read_telegram_section(args.btts_world_output))
    hw = join_sections(read_telegram_section(args.hw_output),
                       read_telegram_section(args.hw_world_output))
    oo05 = join_sections(read_telegram_section(args.oo05_output),
                         read_telegram_section(args.oo05_world_output))
    bb_hw = read_telegram_section(args.bb_hw_output)
    bb_q4 = read_telegram_section(args.bb_q4_output)
    message = build_daily_message(args.date, ou, btts, hw, oo05,
                                  bb_hw_body=bb_hw, bb_q4_body=bb_q4)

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
