#!/usr/bin/env python3
"""Optional, flag-only cross-check of our published picks against other sites.

Deliberately SEPARATE from the four prediction engines: this never runs during
a normal board build and it never changes, filters, or vetoes a pick.  It reads
the per-market Telegram sections the engines already write, fetches two external
sources, and prints a side-by-side AGREE / DIVERGE table using the same emoji
flag style as the in-board auto-flags (⚠).

Sources (per market):
  Over / Under 2.5     -> statarea.com/predictions      (over >=70, under <=40)
  Home Win             -> forebet.com + statarea.com    (either home >=55)
                          both percentages are shown side by side on the row,
                          each flagged ✅ (>=55) / 🟠 (below) / ❔ (missing)
  BTTS                 -> statarea.com/predictions      (Yes >=55, No <=45)
  Over 0.5 Team Goal   -> totalcorner.com/match/today/featured
                          (team "scored goal(s) in all of their last N"  OR
                           opponent "conceded goal(s) in all of their last N",
                           only shown when that streak is >= OO05_MIN_STREAK
                           (10) matches in a row; shorter streaks are dropped)

Home Win is fetched from Forebet.  Cloudflare blocks the site's "More" AJAX
unless the client sends a real browser TLS fingerprint, so the request goes
through ``curl_cffi`` (``impersonate="chrome"``).  That one endpoint returns the
WHOLE fixture list as JSON (every league, not just the first ~40 rows).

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
import os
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
THRESH_HOME = 55        # forebet OR statarea home-win %  -> home agrees
THRESH_BTTS = 55        # statarea BTTS %      -> BTTS Yes agrees (No mirrors)
OO05_MIN_STREAK = 10    # team-to-score: only surface a goal streak of 10+ in a row

TOTALCORNER_URL = "https://www.totalcorner.com/match/today/featured"
TC_CACHE_DIR = Path(".totalcorner_cache")
TC_TTL_SECONDS = 12 * 3600
# The featured list holds 300+ fixtures once the day is loaded, but TotalCorner
# returns only a handful in the small hours before fixtures populate.  A page
# below this floor is a partial snapshot, not a real card, so it must never be
# cached (or served) for the full TTL - that starved the OO05 cross-check.
TC_MIN_ROWS = 50

FOREBET_URL = "https://www.forebet.com/en/football-tips-and-predictions-for-today"
FOREBET_AJAX = "https://www.forebet.com/scripts/getrs.php"
FB_CACHE_DIR = Path(".forebet_cache")
FB_TTL_SECONDS = 12 * 3600
# Ordered profile fallbacks. The bare "chrome" alias is NOT reliably the newest
# preset and gets intermittently 403'd by Cloudflare, so a pinned recent Chrome
# plus Safari presets are tried first.
FB_IMPERSONATE = ("chrome136", "safari", "safari17_0", "chrome")

USER_AGENT = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/128.0.0.0 Safari/537.36"
)

EMOJI_AGREE = "✅"
EMOJI_DIVERGE = "⚠"
EMOJI_NA = "❔"
EMOJI_BELOW = "🟠"     # Home Win source present but below threshold (amber)

AGREE, DIVERGE, NOT_FOUND = "AGREE", "DIVERGE", "NOT_FOUND"
_EMOJI = {AGREE: EMOJI_AGREE, DIVERGE: EMOJI_DIVERGE, NOT_FOUND: EMOJI_NA}

# Fixed order mirrors the VIP board: Over/Under -> BTTS -> Home Win -> OO05.
# The two OO05 sides are listed separately (Home to Score / Away to Score).
MARKET_ORDER = ["over", "under", "btts", "home_win", "oo05"]
GROUP_ORDER = ["over", "under", "btts", "home_win", "oo05_home", "oo05_away"]
MARKET_LABEL = {
    "over": "Over 2.5 goals",
    "under": "Under 2.5 goals",
    "btts": "BTTS",
    "home_win": "Home Win",
    "oo05": "Over 0.5 Team Goal",
}
GROUP_LABEL = {
    "over": "Over 2.5 goals",
    "under": "Under 2.5 goals",
    "btts": "BTTS",
    "home_win": "Home Win",
    "oo05_home": "Home Team to Score",
    "oo05_away": "Away Team to Score",
}

# Which telegram section file carries which market, and which source it maps to.
SECTION_FILES = [
    ("ou_telegram.txt", "ou"),
    ("hw_telegram.txt", "hw"),
    ("btts_telegram.txt", "btts"),
    ("oo05_telegram.txt", "oo05"),
]
SOURCE_LABEL = {"over": "Statarea", "under": "Statarea", "home_win": "Forebet",
                "btts": "Statarea", "oo05": "TotalCorner"}

# Cross-check market -> the prediction_tracker market bucket that carries the
# same bet, so a pick's league track record can be read straight out of
# prediction_history.json.  BTTS splits by side (yes/no); OO05 has a single
# tracker bucket covering both the home and away "to score" sides.
_PT_MARKET = {
    "over": "over25",
    "under": "under25",
    "home_win": "home_win",
    "oo05": "over05_tg",
}


def _pt_market_for(market: str, side: str) -> Optional[str]:
    if market == "btts":
        return "btts_no" if side == "no" else "btts_yes"
    return _PT_MARKET.get(market)


def load_league_health():
    """Load prediction_tracker's rolling per-market league stats.

    Returns ``(stats, tracker)`` where ``stats`` is
    ``{market: {bucket: {"win", "loss", "push"}}}`` over the tracker's rolling
    window.  Best-effort: if the tracker cannot be imported the caller simply
    renders no league-health column.
    """
    try:
        import logging
        # Quiet the tracker's INFO chatter (blacklist load at import time, then
        # the auto-block summary); set on its own logger before importing so the
        # import-time line is suppressed too.
        logging.getLogger("prediction_tracker").setLevel(logging.WARNING)
        import prediction_tracker as pt
        return pt._ensure_bucket_stats(), pt
    except Exception as e:  # noqa: BLE001
        print(f"  ! league health unavailable: {e}", file=sys.stderr)
        return {}, None


def league_health(league: str, market: str, side: str, health) -> Tuple[Optional[float], int, bool]:
    """Return ``(win_pct, decided, below_bar)`` for a league on one market.

    ``win_pct`` is ``None`` when the league has no settled history on the
    market.  ``below_bar`` mirrors the tracker's own auto-block decision, so the
    flag shown here is exactly the bar the board itself uses to drop a market.
    """
    stats, pt = health
    if not stats or pt is None or not league:
        return None, 0, False
    pmarket = _pt_market_for(market, side)
    if not pmarket:
        return None, 0, False
    bucket = pt._league_bucket_key(league)
    counter = (stats.get(pmarket) or {}).get(bucket)
    if not counter:
        return None, 0, False
    decided = int(counter.get("win", 0)) + int(counter.get("loss", 0))
    if decided < 1:
        return None, 0, False
    win_pct = int(counter.get("win", 0)) / decided
    try:
        below = bool(pt.is_blocked_league(league, market=pmarket))
    except Exception:  # noqa: BLE001
        below = False
    return win_pct, decided, below


def _health_cell(win_pct: Optional[float], decided: int, below: bool) -> str:
    """Compact league-health token: ``72% n25`` or ``🔴 38% n21`` (below bar)."""
    if win_pct is None:
        return "—"
    mark = "🔴 " if below else ""
    return f"{mark}{win_pct * 100:.0f}% n{decided}"


AGREED_FILE = Path("crosscheck_agreed.json")


def save_agreed(verdicts: List["Verdict"], date: str) -> int:
    """Persist the cross-check-agreed picks so crosscheck_audit.py can grade them.

    Records are keyed by (date, home, away, market, side) so re-running the same
    day replaces rather than duplicates.  Returns the number of records written
    for this date (0 when nothing agreed).
    """
    agreed = [v for v in verdicts if v.status == AGREE]
    if not agreed:
        return 0
    existing: List[dict] = []
    if AGREED_FILE.exists():
        try:
            existing = json.loads(AGREED_FILE.read_text(encoding="utf-8")).get("picks", [])
        except (json.JSONDecodeError, OSError):
            existing = []
    today = [{
        "date": date,
        "home": v.home,
        "away": v.away,
        "league": v.league,
        "market": v.market,
        "side": v.side,
        "pick_text": v.pick_text,
        "source": v.source,
        "confidence": v.confidence,
        "site": _site_display(v),
    } for v in agreed]
    key = lambda r: (r.get("date"), r.get("home"), r.get("away"), r.get("market"), r.get("side"))
    today_keys = {key(r) for r in today}
    merged = [r for r in existing if key(r) not in today_keys] + today
    merged.sort(key=key)
    payload = {"updated": time.strftime("%Y-%m-%dT%H:%M:%S"), "picks": merged}
    tmp = AGREED_FILE.with_suffix(".json.tmp")
    tmp.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    os.replace(tmp, AGREED_FILE)
    return len(today)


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


def _tc_row_count(html: str) -> int:
    return len(parse_totalcorner(html))


def fetch_totalcorner(date: str, *, force: bool = False) -> str:
    cpath = _tc_cache_path(date)
    try:
        age = time.time() - cpath.stat().st_mtime
    except FileNotFoundError:
        age = None
    if not force and age is not None and age < TC_TTL_SECONDS:
        cached = cpath.read_text(encoding="utf-8", errors="replace")
        # Ignore a cached partial snapshot and refetch instead (see TC_MIN_ROWS).
        if _tc_row_count(cached) >= TC_MIN_ROWS:
            return cached
    last = ""
    for _ in range(3):
        r = requests.get(
            TOTALCORNER_URL,
            headers={"User-Agent": USER_AGENT, "Accept-Language": "en-US,en;q=0.9"},
            timeout=45,
        )
        r.raise_for_status()
        rows = _tc_row_count(r.text)
        if rows >= TC_MIN_ROWS:
            cpath.write_text(r.text, encoding="utf-8")
            return r.text
        last = f"{rows} rows in {len(r.text)} bytes"
        time.sleep(3)
    raise RuntimeError(f"totalcorner featured list looks partial ({last})")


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
# Forebet fetch + parse (Home Win).  Cloudflare blocks the "More" AJAX unless
# the client sends a real browser TLS fingerprint, so requests go through
# curl_cffi (impersonate="chrome") and the JSON payload is cached.
# ---------------------------------------------------------------------------
@dataclass
class ForebetRow:
    home: str
    away: str
    home_pct: int = -1      # 1X2 "1" (home-win) probability, %


def _fb_cache_path(date: str) -> Path:
    FB_CACHE_DIR.mkdir(parents=True, exist_ok=True)
    return FB_CACHE_DIR / f"{date}.json"


def _fb_ajax_url(html: str) -> Optional[str]:
    """Build the getrs.php URL from the page's "More" control.

    The control is ``<span onclick="ltodrows('1x2','YYYY-MM-DD','','0',tz,tzs,tze)">``
    inside ``<div id="mrows">``; its args map straight onto the AJAX query.
    """
    soup = BeautifulSoup(html, "html.parser")
    el = soup.select_one("#mrows span[onclick]")
    if el is None:
        return None
    m = re.search(r"ltodrows\(([^)]*)\)", el.get("onclick", ""))
    if not m:
        return None
    args = [a.strip().strip("'\"") for a in m.group(1).split(",")]
    if len(args) < 7:
        return None
    tp, ind, _blank, order, tz, tzs, tze = args[:7]
    return (f"{FOREBET_AJAX}?ln=en&tp={tp}&in={ind}"
            f"&ord={order}&tz={tz}&tzs={tzs}&tze={tze}")


def _fb_get(session, url: str, *, referer: Optional[str] = None) -> str:
    """One GET on an existing curl_cffi session; raises on non-200."""
    headers = {"Accept-Language": "en-US,en;q=0.9"}
    if referer:
        headers["Referer"] = referer
        headers["X-Requested-With"] = "XMLHttpRequest"
    r = session.get(url, headers=headers, timeout=40)
    if r.status_code != 200:
        raise RuntimeError(f"HTTP {r.status_code}")
    return r.text


def fetch_forebet(date: str, *, force: bool = False) -> str:
    cpath = _fb_cache_path(date)
    try:
        age = time.time() - cpath.stat().st_mtime
    except FileNotFoundError:
        age = None
    if not force and age is not None and age < FB_TTL_SECONDS:
        return cpath.read_text(encoding="utf-8", errors="replace")
    from curl_cffi import requests as creq

    last = "no attempt"
    for imp in FB_IMPERSONATE:
        try:
            # One session per profile so the Cloudflare cookies set on the main
            # page (__cf_bm / clearance) are sent on the getrs.php AJAX call.
            # Without that cookie, Cloudflare answers the AJAX with HTTP 403 and
            # the whole Home Win cross-check comes back with no Forebet data.
            with creq.Session(impersonate=imp) as s:
                ajax = _fb_ajax_url(_fb_get(s, FOREBET_URL))
                if ajax is None:
                    last = f"{imp} -> no 'More' endpoint"
                    continue
                payload = _fb_get(s, ajax, referer=FOREBET_URL)
                cpath.write_text(payload, encoding="utf-8")
                return payload
        except Exception as e:  # noqa: BLE001
            last = f"{imp} -> {type(e).__name__}: {e}"
        time.sleep(1.5)
    raise RuntimeError(f"forebet fetch failed ({last})")


def parse_forebet(payload: str) -> List[ForebetRow]:
    """Parse the getrs.php JSON: [[{HOST_NAME, GUEST_NAME, Pred_1, ...}, ...]]."""
    rows: List[ForebetRow] = []
    try:
        data = json.loads(payload)
    except json.JSONDecodeError:
        return rows
    recs = data[0] if isinstance(data, list) and data and isinstance(data[0], list) else data
    if not isinstance(recs, list):
        return rows
    for rec in recs:
        if not isinstance(rec, dict):
            continue
        home = str(rec.get("HOST_NAME") or "").strip()
        away = str(rec.get("GUEST_NAME") or "").strip()
        if not home or not away:
            continue
        try:
            pct = int(rec.get("Pred_1", -1))
        except (TypeError, ValueError):
            pct = -1
        rows.append(ForebetRow(home=home, away=away, home_pct=pct))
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
        # Second chance for heavily abbreviated names ("Dag & Red" vs
        # "Dagenham & Redbridge") the strict matcher rejects.  Additive only.
        row = sa.fuzzy_find_loose(rows, home, away)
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
    side: str
    pick_text: str
    confidence: Optional[float]
    source: str
    site_value: str
    status: str
    emoji: str
    detail: str = ""
    alt_value: str = ""   # secondary site number (Home Win: Statarea beside Forebet)
    league: str = ""
    health: str = ""      # league rolling record for this market, e.g. "72% n25"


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


_OO05_SKIP = "skip"   # no scoring streak at all -> omitted from the report


def _streak(facts: str, team: str, verb: str) -> Optional[int]:
    """Return N for "<Team> team <verb> goal(s) in all of their last N matches"."""
    m = re.search(
        rf"{team} team {verb} goal\(s\) in all of their last (\d+) matches", facts)
    return int(m.group(1)) if m else None


def _oo05_verdict(pick: OurPick, row, swapped: bool) -> Tuple[str, str, str]:
    if row is None:
        return NOT_FOUND, "-", "fixture not on totalcorner featured list"
    # TotalCorner labels facts from the home side of ITS row.  If our fixture
    # matched with the teams the other way round, flip which prefix is "ours".
    home_pfx = "Away" if swapped else "Home"
    away_pfx = "Home" if swapped else "Away"
    facts = row.facts
    if pick.side == "home":
        pos = [(_streak(facts, home_pfx, "scored"), "scored"),
               (_streak(facts, away_pfx, "conceded"), "opp conceded")]
        neg = [(_streak(facts, away_pfx, "scored"), "opp scored"),
               (_streak(facts, home_pfx, "conceded"), "we conceded")]
    else:
        pos = [(_streak(facts, away_pfx, "scored"), "scored"),
               (_streak(facts, home_pfx, "conceded"), "opp conceded")]
        neg = [(_streak(facts, home_pfx, "scored"), "opp scored"),
               (_streak(facts, away_pfx, "conceded"), "we conceded")]

    # Streak length N ("scored 7 in a row") is included so the reviewer can see
    # how many matches back the record runs — most useful on the good side.
    # Only a sustained streak of OO05_MIN_STREAK (10) or more is surfaced; a
    # shorter goal streak is not a strong enough signal to show (see the
    # team-to-score cross-check policy), so those fixtures are dropped.
    pos_bits = [f"{label} {n} in a row" for n, label in pos if n and n >= OO05_MIN_STREAK]
    if pos_bits:
        return AGREE, " + ".join(pos_bits), ""
    neg_bits = [f"{label} {n} in a row" for n, label in neg if n and n >= OO05_MIN_STREAK]
    if neg_bits:
        return DIVERGE, " + ".join(neg_bits), ""
    return DIVERGE, "no streak", _OO05_SKIP


def _home_win_src(label: str, pct: int) -> str:
    """One source's cell for a Home Win row, flagged so a weak/missing source
    is visible at a glance: ``FB 62%✅`` (at/above threshold), ``FB 46%🟠``
    (below threshold, amber), ``FB ❔`` (fixture not carried by that source)."""
    if pct < 0:
        return f"{label} {EMOJI_NA}"
    flag = EMOJI_AGREE if pct >= THRESH_HOME else EMOJI_BELOW
    return f"{label} {pct}%{flag}"


def _home_win_verdict(pick: OurPick, fb_row, sa_row) -> Tuple[str, str, str, str]:
    """Return (status, site_value, alt_value, detail) for a Home Win pick.

    Forebet and Statarea are shown side by side, each with its own percentage
    and a per-source emoji flag (✅ at/above threshold, 🟠 below, ❔ missing).
    The verdict is a UNION: the pick agrees when EITHER site puts home at or
    above the threshold, so a strong Statarea number is not discarded just
    because Forebet is lukewarm (and vice versa).  Only when neither site
    carries the fixture is the pick "not found".
    """
    fb = fb_row.home_pct if fb_row is not None else -1
    sa = sa_row.home_vote if sa_row is not None else -1

    fb_cell = _home_win_src("FB", fb)
    sa_cell = _home_win_src("SA", sa)

    if fb < 0 and sa < 0:
        return NOT_FOUND, fb_cell, sa_cell, "fixture not on forebet or statarea"

    status = AGREE if (fb >= THRESH_HOME or sa >= THRESH_HOME) else DIVERGE
    detail = (f"forebet {fb if fb >= 0 else '-'}% / "
              f"statarea {sa if sa >= 0 else '-'}% (either >= {THRESH_HOME})")
    return status, fb_cell, sa_cell, detail


def build_verdicts(picks: List[OurPick], sa_rows: List, tc_rows: List,
                   fb_rows: Optional[List] = None, health=None) -> List[Verdict]:
    fb_rows = fb_rows or []
    health = health if health is not None else load_league_health()
    out: List[Verdict] = []
    for p in picks:
        alt_value = ""
        if p.market == "home_win":
            # Show Forebet AND Statarea side by side, each with its own %.
            # Either source meeting the threshold makes the pick agree.
            fb_row, _ = _match_fixture(fb_rows, p.home, p.away)
            sa_row, _ = _match_fixture(sa_rows, p.home, p.away)
            status, value, alt_value, detail = _home_win_verdict(p, fb_row, sa_row)
            source = "Forebet/Statarea"
        elif p.market == "oo05":
            row, swapped = _match_fixture(tc_rows, p.home, p.away)
            status, value, detail = _oo05_verdict(p, row, swapped)
            source = "TotalCorner"
            if detail == _OO05_SKIP:
                # Neither side shows a scoring streak -> the site has nothing to
                # say, so drop the pick entirely to keep the reports uncluttered.
                continue
        else:
            row, _ = _match_fixture(sa_rows, p.home, p.away)
            status, value, detail = _statarea_verdict(p, row)
            source = "Statarea"
        out.append(Verdict(
            home=p.home, away=p.away, market=p.market, side=p.side, pick_text=p.pick_text,
            confidence=p.confidence, source=source,
            site_value=value, status=status, emoji=_EMOJI[status], detail=detail,
            alt_value=alt_value,
            league=p.league,
            health=_health_cell(*league_health(p.league, p.market, p.side, health)),
        ))
    return out


# ---------------------------------------------------------------------------
# Rendering
# ---------------------------------------------------------------------------
def _truncate(s: str, width: int) -> str:
    return s if len(s) <= width else s[: width - 1] + "…"


def _site_display(v: Verdict) -> str:
    """Site cell text; Home Win rows show both sources (Forebet and Statarea)."""
    return f"{v.site_value}  {v.alt_value}".rstrip() if v.alt_value else v.site_value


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


def _group_key(v: Verdict) -> str:
    """Group key for display; OO05 is split into home-score / away-score."""
    if v.market == "oo05":
        return "oo05_away" if v.side == "away" else "oo05_home"
    return v.market


def render(verdicts: List[Verdict], date: str) -> List[str]:
    lines: List[str] = []
    lines.append("=" * 72)
    lines.append(f"  CROSS-CHECK vs OTHER SITES  ·  {date}   (optional, flag-only)")
    lines.append("=" * 72)
    if not verdicts:
        lines.append("  no picks to cross-check.")
        lines.append("")
        return lines

    headers = ["#", "Match", "Yours", "Site", "League", "Result"]
    widths = [3, 32, 7, 20, 13, 14]
    aligns = ["l", "l", "r", "r", "l", "l"]

    by_group: dict = {}
    for v in verdicts:
        by_group.setdefault(_group_key(v), []).append(v)

    idx = 0
    for group_name in GROUP_ORDER:
        group = by_group.get(group_name)
        if not group:
            continue
        lines.append("")
        srcs = list(dict.fromkeys(v.source for v in group))
        lines.append(f"{GROUP_LABEL.get(group_name, group_name)}   ({'/'.join(srcs)})")
        rows = []
        for v in group:
            idx += 1
            match = _truncate(f"{v.home} vs {v.away}", widths[1])
            yours = "-" if v.confidence is None else f"{v.confidence:.1f}%"
            label = {AGREE: "agree", DIVERGE: "diverge", NOT_FOUND: "not found"}[v.status]
            rows.append([str(idx), match, yours, _site_display(v), v.health or "—",
                         f"{v.emoji} {label}"])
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
# Telegram digest — SEPARATE message.  Agree-only: just the ✅ picks, to keep
# the digest short.  Diverging picks (including the OO05 "opposite" ones) are
# omitted here — they still appear in the full text cross-check report.
# Home-score and away-score OO05 picks are shown in their own sections.  Never
# touches the daily board (telegram.txt / *_telegram.txt).
# ---------------------------------------------------------------------------
def render_telegram(verdicts: List[Verdict], date: str) -> str:
    shown = [v for v in verdicts if v.status == AGREE]
    lines = [f"🔎 Cross-check vs other sites  ·  {date}", ""]
    if not shown:
        lines.append("no picks to show for the sites today.")
        return "\n".join(lines)

    by_group: dict = {}
    for v in shown:
        by_group.setdefault(_group_key(v), []).append(v)

    for group_name in GROUP_ORDER:
        group = by_group.get(group_name)
        if not group:
            continue
        srcs = list(dict.fromkeys(v.source for v in group))
        lines.append(f"{GROUP_LABEL.get(group_name, group_name)}  ({'/'.join(srcs)})")
        for v in group:
            match = _truncate(f"{v.home} vs {v.away}", 36)
            yours = "-" if v.confidence is None else f"{v.confidence:.1f}%"
            lg = f"  · {v.health}" if v.health and v.health != "—" else ""
            lines.append(
                f"  {EMOJI_AGREE} {match.ljust(36)}  yours {yours:<6}  site {_site_display(v)}{lg}")
        lines.append("")

    lines.append(f"{len(shown)} agreed  (of {len(verdicts)} checked)")
    return "\n".join(lines)


def _send_telegram(text: str, target: str = "both") -> bool:
    """Post the digest as its own Telegram message, reusing the board sender.

    ``target`` is one of ``free`` / ``vip`` / ``both`` — the same chats the
    daily board is delivered to.
    """
    try:
        import send_local_telegram as slt  # loads .env credentials on import
    except Exception as e:  # noqa: BLE001
        print(f"  ! telegram sender unavailable: {e}", file=sys.stderr)
        return False

    token = os.getenv("TELEGRAM_BOT_TOKEN")
    if not token:
        print("  ! telegram not configured (TELEGRAM_BOT_TOKEN)", file=sys.stderr)
        return False

    targets = []
    if target in ("free", "both") and os.getenv("TELEGRAM_CHAT_ID"):
        targets.append(("CROSSCHECK-FREE", os.getenv("TELEGRAM_CHAT_ID")))
    if target in ("vip", "both") and os.getenv("TELEGRAM_VIP_CHAT_ID"):
        targets.append(("CROSSCHECK-VIP", os.getenv("TELEGRAM_VIP_CHAT_ID")))
    if not targets:
        print("  ! no telegram chat id configured (TELEGRAM_CHAT_ID / TELEGRAM_VIP_CHAT_ID)",
              file=sys.stderr)
        return False

    ok = True
    for label, chat in targets:
        ok = slt._send(token, chat, text, label, as_pre=True) and ok
    return ok


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------
def main(argv: Optional[Sequence[str]] = None) -> int:
    p = argparse.ArgumentParser(prog="site_crosscheck", description=__doc__)
    p.add_argument("--date", default=None, help="YYYY-MM-DD run date (default: today).")
    p.add_argument("--picks-dir", default=".", help="Folder holding the *_telegram.txt sections.")
    p.add_argument("--fetch", action="store_true",
                   help="Force-refresh the site caches (statarea + totalcorner + forebet).")
    p.add_argument("--out", metavar="FILE", help="Write the report here as well as stdout.")
    p.add_argument("--telegram", action="store_true",
                   help="Also post an agree-only digest as its own Telegram message.")
    p.add_argument("--telegram-target", choices=["free", "vip", "both"], default="both",
                   help="Which chat(s) the digest goes to (default both).")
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

    fb_rows: List = []
    try:
        fb_rows = parse_forebet(fetch_forebet(date, force=args.fetch))
    except Exception as e:  # noqa: BLE001
        print(f"  ! forebet unavailable: {e}", file=sys.stderr)

    verdicts = build_verdicts(picks, sa_rows, tc_rows, fb_rows)
    report = "\n".join(render(verdicts, date)) + "\n"
    print(report, end="")

    try:
        saved = save_agreed(verdicts, date)
        if saved:
            print(f"  agreed picks -> {AGREED_FILE} ({saved} for {date})", file=sys.stderr)
    except Exception as e:  # noqa: BLE001
        print(f"  ! could not persist agreed picks: {e}", file=sys.stderr)

    if args.out:
        Path(args.out).write_text(report, encoding="utf-8")
        print(f"  report -> {args.out}", file=sys.stderr)

    if args.telegram:
        if not any(v.status == AGREE for v in verdicts):
            print("  cross-check: no agreeing picks - telegram digest skipped", file=sys.stderr)
        elif _send_telegram(render_telegram(verdicts, date), args.telegram_target):
            print("  cross-check digest sent", file=sys.stderr)
        else:
            print("  ! cross-check digest NOT sent", file=sys.stderr)

    return 0


if __name__ == "__main__":
    sys.exit(main())
