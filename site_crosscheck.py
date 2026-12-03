#!/usr/bin/env python3
"""Optional, flag-only cross-check of our published picks against other sites.

Deliberately SEPARATE from the four prediction engines: this never runs during
a normal board build and it never changes, filters, or vetoes a pick.  It reads
the per-market Telegram sections the engines already write, fetches two external
sources, and prints a side-by-side AGREE / DIVERGE table using the same emoji
flag style as the in-board auto-flags (⚠).

Sources (per market):
  Over / Under 2.5     -> statarea.com/predictions      (over >=70, under <=40)
  Home Win             -> statarea.com/predictions      (home >=50)
  BTTS                 -> statarea.com/predictions      (Yes >=55, No <=45)
  Over 0.5 Team Goal   -> totalcorner.com/match/today/featured
                          (team "scored goal(s) in all of their last N"  OR
                           opponent "conceded goal(s) in all of their last N")

Statarea fetch/parse and all team-name normalisation/fuzzy matching are reused
from ``statarea_compare`` so the two tools never fork the matching logic.

Usage:
  python site_crosscheck.py --date 2026-12-03
  python site_crosscheck.py --date 2026-12-03 --fetch          # refresh caches
  python site_crosscheck.py --date 2026-12-03 --out crosscheck.txt
"""

from __future__ import annotations

import argparse
import difflib
import json
import re
import sys
import time
from dataclasses import dataclass, asdict
from pathlib import Path
from typing import List, Optional, Sequence, Tuple

import requests
from bs4 import BeautifulSoup

import statarea_compare as sa

# ---------------------------------------------------------------------------
# Tunables
# ---------------------------------------------------------------------------
THRESH_OVER = 70        # statarea over-2.5 %  -> over  agrees
THRESH_UNDER = 40       # statarea over-2.5 %  -> under agrees
THRESH_HOME = 50        # statarea home-win %  -> home  agrees
THRESH_BTTS = 55        # statarea BTTS %      -> BTTS Yes agrees (No mirrors)

TOTALCORNER_URL = "https://www.totalcorner.com/match/today/featured"
TC_CACHE_DIR = Path(".totalcorner_cache")
TC_TTL_SECONDS = 12 * 3600

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/128.0.0.0 Safari/537.36"
)

EMOJI_AGREE = "✅"
EMOJI_DIVERGE = "⚠"
EMOJI_NA = "❔"

AGREE, DIVERGE, NOT_FOUND = "AGREE", "DIVERGE", "NOT_FOUND"
_EMOJI = {AGREE: EMOJI_AGREE, DIVERGE: EMOJI_DIVERGE, NOT_FOUND: EMOJI_NA}

# Fixed market order mirrors the VIP board: Over/Under -> BTTS -> HW -> OO05.
MARKET_ORDER = ["over", "under", "btts", "home_win", "oo05"]
MARKET_LABEL = {
    "over": "Over 2.5 goals",
    "under": "Under 2.5 goals",
    "btts": "BTTS",
    "home_win": "Home Win",
    "oo05": "Over 0.5 Team Goal",
}

# Which telegram section file carries which market, and which source it maps to.
SECTION_FILES = [
    ("ou_telegram.txt", "ou"),
    ("hw_telegram.txt", "hw"),
    ("btts_telegram.txt", "btts"),
    ("oo05_telegram.txt", "oo05"),
]
SOURCE_LABEL = {"over": "Statarea", "under": "Statarea", "home_win": "Statarea",
                "btts": "Statarea", "oo05": "TotalCorner"}


# ---------------------------------------------------------------------------
# Our picks — parsed from the engines' Telegram sections
# ---------------------------------------------------------------------------
@dataclass
class OurPick:
    home: str
    away: str
    market: str                 # over | under | btts | home_win | oo05
    side: str = ""              # "" | yes|no | home|away
    pick_text: str = ""
    confidence: Optional[float] = None
    league: str = ""
    date: str = ""


_FIX_RE = re.compile(r"^\s*\d+\.\s+(.+?)\s+vs\s+(.+?)\s*$")
_DATE_RE = re.compile(r"^\s+Date:\s*(\d{4}-\d{2}-\d{2})\s*$")
_LEAGUE_RE = re.compile(r"^\s+League:\s*(.+?)\s*$")
_PICK_RE = re.compile(
    r"^\s+Pick:\s+(.+?)\s*·\s*(?:High|Medium|Low)\s+confidence\s*\((\d+(?:\.\d+)?)\s*%\)"
)


def _classify(section: str, pick_text: str) -> Tuple[str, str]:
    t = pick_text.lower()
    if section == "ou":
        if t.startswith("over"):
            return "over", ""
        if t.startswith("under"):
            return "under", ""
    elif section == "hw":
        return "home_win", ""
    elif section == "btts":
        return "btts", ("no" if "no" in t else "yes")
    elif section == "oo05":
        return "oo05", ("away" if t.startswith("away") else "home")
    return "", ""


def parse_sections(picks_dir: Path) -> List[OurPick]:
    """Parse every fixture block out of the four ``*_telegram.txt`` sections."""
    picks: List[OurPick] = []
    for fname, section in SECTION_FILES:
        path = picks_dir / fname
        if not path.exists():
            continue
        cur: Optional[OurPick] = None
        for line in path.read_text(encoding="utf-8", errors="replace").splitlines():
            m = _FIX_RE.match(line)
            if m:
                if cur is not None and cur.market:
                    picks.append(cur)
                cur = OurPick(home=m.group(1).strip(), away=m.group(2).strip(), market="")
                continue
            if cur is None:
                continue
            m = _DATE_RE.match(line)
            if m:
                cur.date = m.group(1)
                continue
            m = _LEAGUE_RE.match(line)
            if m:
                cur.league = m.group(1)
                continue
            m = _PICK_RE.match(line)
            if m:
                cur.pick_text = m.group(1).strip()
                cur.confidence = float(m.group(2))
                cur.market, cur.side = _classify(section, cur.pick_text)
        if cur is not None and cur.market:
            picks.append(cur)
    return picks


# ---------------------------------------------------------------------------
# TotalCorner fetch + parse
# ---------------------------------------------------------------------------
@dataclass
class TCRow:
    home: str
    away: str
    facts: str


def _tc_cache_path(date: str) -> Path:
    TC_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    return TC_CACHE_DIR / f"{date}.html"


def fetch_totalcorner(date: str, *, force: bool = False) -> str:
    cpath = _tc_cache_path(date)
    try:
        age = time.time() - cpath.stat().st_mtime
    except FileNotFoundError:
        age = None
    if not force and age is not None and age < TC_TTL_SECONDS:
        return cpath.read_text(encoding="utf-8", errors="replace")
    r = requests.get(
        TOTALCORNER_URL,
        headers={"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"},
        timeout=45,
    )
    r.raise_for_status()
    cpath.write_text(r.text, encoding="utf-8")
    return r.text


def parse_totalcorner(html: str) -> List[TCRow]:
    soup = BeautifulSoup(html, "html.parser")
    table = soup.find("table", class_="match_table")
    if table is None:
        return []
    tbody = table.find("tbody", class_="tbody_match")
    if tbody is None:
        return []
    rows: List[TCRow] = []
    for tr in tbody.find_all("tr", recursive=False):
        teams: List[str] = []
        for a in tr.find_all("a", href=re.compile(r"/team/view/")):
            name = a.get_text(strip=True)
            if name and name not in teams:
                teams.append(name)
        ul = tr.find("ul", class_="match_facts")
        if len(teams) < 2 or ul is None:
            continue
        facts = re.sub(r"\s+", " ", ul.get_text(" ", strip=True))
        rows.append(TCRow(home=teams[0], away=teams[1], facts=facts))
    return rows


# ---------------------------------------------------------------------------
# Fixture matching (reuses statarea_compare normalisation + fuzzy matching)
# ---------------------------------------------------------------------------
def _is_swapped(row, home: str, away: str) -> bool:
    rh, ra = sa._norm(row.home), sa._norm(row.away)
    oh, oa = sa._norm(home), sa._norm(away)
    direct = (difflib.SequenceMatcher(None, oh, rh).ratio()
              + difflib.SequenceMatcher(None, oa, ra).ratio())
    cross = (difflib.SequenceMatcher(None, oh, ra).ratio()
             + difflib.SequenceMatcher(None, oa, rh).ratio())
    return cross > direct


def _match_fixture(rows, home: str, away: str):
    """Return (row, swapped) for our fixture, or (None, False) when absent."""
    if not rows:
        return None, False
    nh = sa._resolve_alias(sa._norm(home))
    na = sa._resolve_alias(sa._norm(away))
    row = sa.build_lookup(rows).get((nh, na))
    if row is not None:
        return row, False
    row = sa.fuzzy_find(rows, home, away)
    if row is None:
        return None, False
    return row, _is_swapped(row, home, away)


# ---------------------------------------------------------------------------
# Verdicts
# ---------------------------------------------------------------------------
@dataclass
class Verdict:
    home: str
    away: str
    market: str
    pick_text: str
    confidence: Optional[float]
    source: str
    site_value: str
    status: str
    emoji: str
    detail: str = ""


def _statarea_verdict(pick: OurPick, row) -> Tuple[str, str, str]:
    if row is None:
        return NOT_FOUND, "-", "fixture not on statarea card"
    if pick.market == "over":
        v = row.o25
        if v < 0:
            return NOT_FOUND, "-", "no over-2.5 column"
        return (AGREE if v >= THRESH_OVER else DIVERGE), f"{v}%", f"over25 {v}% (need >= {THRESH_OVER})"
    if pick.market == "under":
        v = row.o25
        if v < 0:
            return NOT_FOUND, "-", "no over-2.5 column"
        return (AGREE if v <= THRESH_UNDER else DIVERGE), f"{v}%", f"over25 {v}% (need <= {THRESH_UNDER})"
    if pick.market == "home_win":
        v = row.home_vote
        if v < 0:
            return NOT_FOUND, "-", "no 1X2 column"
        return (AGREE if v >= THRESH_HOME else DIVERGE), f"{v}%", f"home {v}% (need >= {THRESH_HOME})"
    if pick.market == "btts":
        v = row.bts
        if v < 0:
            return NOT_FOUND, "-", "no BTTS column"
        if pick.side == "no":
            return (AGREE if v <= (100 - THRESH_BTTS) else DIVERGE), f"{v}%", f"btts {v}% (need <= {100 - THRESH_BTTS})"
        return (AGREE if v >= THRESH_BTTS else DIVERGE), f"{v}%", f"btts {v}% (need >= {THRESH_BTTS})"
    return NOT_FOUND, "-", ""


def _oo05_verdict(pick: OurPick, row, swapped: bool) -> Tuple[str, str, str]:
    if row is None:
        return NOT_FOUND, "-", "fixture not on totalcorner featured list"
    # TotalCorner labels facts from the home side of ITS row.  If our fixture
    # matched with the teams the other way round, flip which prefix is "ours".
    home_pfx = "Away" if swapped else "Home"
    away_pfx = "Home" if swapped else "Away"
    facts = row.facts
    if pick.side == "home":
        scored = f"{home_pfx} team scored goal(s) in all of their last" in facts
        conceded = f"{away_pfx} team conceded goal(s) in all of their last" in facts
    else:
        scored = f"{away_pfx} team scored goal(s) in all of their last" in facts
        conceded = f"{home_pfx} team conceded goal(s) in all of their last" in facts
    bits = []
    if scored:
        bits.append("scored in all")
    if conceded:
        bits.append("opp conceded in all")
    return (AGREE if (scored or conceded) else DIVERGE), (" + ".join(bits) if bits else "no streak"), ""


def build_verdicts(picks: List[OurPick], sa_rows: List, tc_rows: List) -> List[Verdict]:
    out: List[Verdict] = []
    for p in picks:
        if p.market == "oo05":
            row, swapped = _match_fixture(tc_rows, p.home, p.away)
            status, value, detail = _oo05_verdict(p, row, swapped)
        else:
            row, _ = _match_fixture(sa_rows, p.home, p.away)
            status, value, detail = _statarea_verdict(p, row)
        out.append(Verdict(
            home=p.home, away=p.away, market=p.market, pick_text=p.pick_text,
            confidence=p.confidence, source=SOURCE_LABEL.get(p.market, "?"),
            site_value=value, status=status, emoji=_EMOJI[status], detail=detail,
        ))
    return out


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------
def _truncate(s: str, width: int) -> str:
    return s if len(s) <= width else s[: width - 1] + "…"


def _table(headers: Sequence[str], widths: Sequence[int], aligns: Sequence[str],
           rows: Sequence[Sequence[str]]) -> List[str]:
    def fmt(cells: Sequence[str]) -> str:
        out = []
        for cell, w, al in zip(cells, widths, aligns):
            out.append(cell.ljust(w) if al == "l" else cell.rjust(w))
        return "  ".join(out).rstrip()
    lines = [fmt(headers), "  ".join("-" * w for w in widths)]
    lines += [fmt(r) for r in rows]
    return lines


def render(verdicts: List[Verdict], date: str) -> List[str]:
    lines: List[str] = []
    lines.append("=" * 72)
    lines.append(f"  CROSS-CHECK vs OTHER SITES  ·  {date}   (optional, flag-only)")
    lines.append("=" * 72)
    if not verdicts:
        lines.append("  no picks to cross-check.")
        lines.append("")
        return lines

    headers = ["#", "Match", "Yours", "Site", "Result"]
    widths = [3, 34, 7, 11, 14]
    aligns = ["l", "l", "r", "r", "l"]

    by_market = {}
    for v in verdicts:
        by_market.setdefault(v.market, []).append(v)

    idx = 0
    for market in MARKET_ORDER:
        group = by_market.get(market)
        if not group:
            continue
        lines.append("")
        lines.append(f"{MARKET_LABEL.get(market, market)}   ({SOURCE_LABEL.get(market, '?')})")
        rows = []
        for v in group:
            idx += 1
            match = _truncate(f"{v.home} vs {v.away}", widths[1])
            yours = "-" if v.confidence is None else f"{v.confidence:.1f}%"
            label = {AGREE: "agree", DIVERGE: "diverge", NOT_FOUND: "not found"}[v.status]
            rows.append([str(idx), match, yours, v.site_value, f"{v.emoji} {label}"])
        lines += _table(headers, widths, aligns, rows)

    counts = {AGREE: 0, DIVERGE: 0, NOT_FOUND: 0}
    for v in verdicts:
        counts[v.status] += 1
    lines.append("")
    lines.append(
        f"  {EMOJI_AGREE} agree {counts[AGREE]}    "
        f"{EMOJI_DIVERGE} diverge {counts[DIVERGE]}    "
        f"{EMOJI_NA} not found {counts[NOT_FOUND]}    "
        f"(total {len(verdicts)})"
    )
    lines.append("")
    return lines


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main(argv: Optional[Sequence[str]] = None) -> int:
    p = argparse.ArgumentParser(prog="site_crosscheck", description=__doc__)
    p.add_argument("--date", default=None, help="YYYY-MM-DD run date (default: today).")
    p.add_argument("--picks-dir", default=".", help="Folder holding the *_telegram.txt sections.")
    p.add_argument("--fetch", action="store_true", help="Force-refresh both site caches.")
    p.add_argument("--out", metavar="FILE", help="Write the report here as well as stdout.")
    args = p.parse_args(list(argv) if argv else None)

    try:
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[attr-defined]
    except (AttributeError, OSError):
        pass

    date = args.date or time.strftime("%Y-%m-%d")
    picks_dir = Path(args.picks_dir)

    picks = parse_sections(picks_dir)

    sa_rows: List = []
    try:
        sa_rows = sa.parse_card(sa.fetch_card(date=date, force=args.fetch))
    except Exception as e:  # noqa: BLE001
        print(f"  ! statarea unavailable: {e}", file=sys.stderr)

    tc_rows: List = []
    try:
        tc_rows = parse_totalcorner(fetch_totalcorner(date, force=args.fetch))
    except Exception as e:  # noqa: BLE001
        print(f"  ! totalcorner unavailable: {e}", file=sys.stderr)

    verdicts = build_verdicts(picks, sa_rows, tc_rows)
    report = "\n".join(render(verdicts, date)) + "\n"
    print(report, end="")

    if args.out:
        Path(args.out).write_text(report, encoding="utf-8")
        print(f"  report -> {args.out}", file=sys.stderr)

    return 0


if __name__ == "__main__":
    sys.exit(main())
