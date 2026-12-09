#!/usr/bin/env python3
"""Live per-fixture bookmaker odds + value (edge) gate.

Why this exists
---------------
Every engine in this project selects picks on *model probability* alone. With no
market price attached, an 82%-probability pick looks strong even when the market
prices that same outcome at 1.12 (implied probability 89%) — i.e. it is a
losing bet that just wins often. This module supplies the missing half: real
per-fixture decimal odds from API-Football, so each engine can demand that its
model actually *beat the price* (``utils.value_gate_passes``) before a pick is
published.

Source & cost
-------------
API-Football (``v3.football.api-sports.io``), the same provider this project
already bills for match results in ``fetch_results.py``. Two calls per date
(``/fixtures`` + ``/odds``), each cached on disk under ``.odds_cache/<date>.json``
so repeated local runs never re-hit the API.

Never crashes the pipeline
--------------------------
Every network/parse failure degrades to "no odds for that fixture", which the
engine turns into "not published" under ``ODDS_REQUIRE`` (the default). Odds are
a filter, never a hard dependency that can take the board down with an exception.
"""

from __future__ import annotations

import difflib
import json
import logging
import os
import re
import unicodedata
from datetime import datetime
from pathlib import Path

import requests

from config import (
    ODDS_ENABLED,
    ODDS_REQUIRE,
    ODDS_MIN_EDGE_PCT,
    ODDS_API_URL,
    ODDS_CACHE_DIR,
    ODDS_BOOKMAKER_AGG,
    ODDS_MIN_TEAM_MATCH,
    ODDS_TEAM_ALIASES,
    ODDS_REQUEST_TIMEOUT,
)
from utils import value_gate_passes, implied_probability

logger = logging.getLogger(__name__)

API_FOOTBALL_KEY = os.environ.get("API_FOOTBALL_KEY", "")

# Our canonical market/side keys. Each maps onto one API-Football bet/value.
HOME_WIN = "home_win"
OVER25_OVER = "over25_over"
OVER25_UNDER = "over25_under"
BTTS_YES = "btts_yes"
BTTS_NO = "btts_no"
OO05_HOME = "oo05_home"
OO05_AWAY = "oo05_away"


# =============================================================================
# TEAM-NAME MATCHING
# =============================================================================
# Soccerbase and API-Football name the same club differently ("Dag & Red" vs
# "Dagenham & Redbridge", "West Brom" vs "West Bromwich Albion"). We normalise
# hard, then match conservatively: a wrong match would attach another match's
# odds to our pick, which is worse than no odds at all. Ambiguous matches are
# deliberately rejected (-> no odds -> not published under strict mode).
_CLUB_NOISE = {
    "fc", "afc", "sc", "cf", "ac", "sk", "if", "bk", "fck", "cd", "ca",
    "club", "de", "the", "team", "u21", "u23", "u19", "u20", "ii",
}


def normalize_team(name: str) -> str:
    """Lowercase, de-accent, strip punctuation and common club noise words."""
    if not name:
        return ""
    s = unicodedata.normalize("NFKD", str(name))
    s = s.encode("ascii", "ignore").decode("ascii").lower()
    s = re.sub(r"[^a-z0-9 ]+", " ", s)
    tokens = [t for t in s.split() if t and t not in _CLUB_NOISE]
    return " ".join(tokens)


def _token_match(x: str, y: str) -> bool:
    if x == y:
        return True
    # Acronym/prefix tolerance: "man" ~ "manchester", "utd" ~ "united".
    if len(x) >= 3 and y.startswith(x):
        return True
    if len(y) >= 3 and x.startswith(y):
        return True
    return False


def teams_match(a: str, b: str) -> bool:
    """Conservative same-club test over normalised names."""
    if not a or not b:
        return False
    if a == b:
        return True
    ta, tb = a.split(), b.split()
    # Token-set containment where every token of the shorter side is a
    # prefix/acronym of a token on the longer side ("man city" ~ "manchester city").
    short, long_ = (ta, tb) if len(ta) <= len(tb) else (tb, ta)
    if short and all(any(_token_match(x, y) for y in long_) for x in short):
        return True
    return difflib.SequenceMatcher(None, a, b).ratio() >= ODDS_MIN_TEAM_MATCH


def _resolve_alias(name: str) -> str:
    """Map a known Soccerbase name onto its API-Football name (user-editable)."""
    if not ODDS_TEAM_ALIASES:
        return name
    key = normalize_team(name)
    for src, dst in ODDS_TEAM_ALIASES.items():
        if normalize_team(src) == key:
            return dst
    return name


# =============================================================================
# PARSING (pure functions — network-free, unit-testable)
# =============================================================================
def _line_of(value: str, handicap) -> str:
    """Extract the goals line ("2.5", "0.5") from a value or its handicap."""
    if handicap not in (None, ""):
        try:
            return f"{float(handicap):g}"
        except (TypeError, ValueError):
            pass
    m = re.search(r"(\d+(?:\.\d+)?)", str(value))
    return m.group(1) if m else ""


def classify_bet(bet_name: str, value: str, handicap=None) -> str | None:
    """Map an API-Football (bet, value) pair onto our market/side key.

    Name-based (not id-based) on purpose: bet ids are less stable across
    bookmakers than the human-readable bet names.
    """
    b = (bet_name or "").lower()
    v = (value or "").lower().strip()
    line = _line_of(v, handicap)

    if "both teams" in b or b.strip() == "btts" or "btts" in b:
        if v in ("yes", "gg"):
            return BTTS_YES
        if v in ("no", "ng"):
            return BTTS_NO
        return None

    if "match winner" in b or "1x2" in b or b.strip() in ("winner", "full time result"):
        return HOME_WIN if v == "home" else None

    # Team totals must be checked BEFORE the whole-match total block, because
    # their bet names also contain "total"/"over-under".
    home_side = "home" in b or "team 1" in b
    away_side = "away" in b or "team 2" in b
    if ("team total" in b or "team goals" in b or "total" in b) and (home_side or away_side):
        if v.startswith("over") and line in ("0.5", "0.50"):
            if home_side and not away_side:
                return OO05_HOME
            if away_side and not home_side:
                return OO05_AWAY

    if "over/under" in b or "goals over" in b or ("total" in b and "goals" in b) or "total goals" in b:
        if v.startswith("over") and line == "2.5":
            return OVER25_OVER
        if v.startswith("under") and line == "2.5":
            return OVER25_UNDER

    return None


def _aggregate(values, agg: str):
    vals = [float(x) for x in values if x]
    if not vals:
        return None
    if agg == "max":
        return max(vals)
    return sum(vals) / len(vals)


def parse_odds(fixtures_payload: dict, odds_payload: dict, agg: str = "mean"):
    """Join /fixtures (names) with /odds (prices) into per-fixture odds.

    Returns a list of records::

        {"date": "YYYY-MM-DD", "home": "...", "away": "...",
         "home_norm": "...", "away_norm": "...",
         "odds": {"home_win": 1.90, "over25_over": 1.75, ...}}
    """
    index = {}
    for row in (fixtures_payload or {}).get("response", []) or []:
        fx = row.get("fixture", {}) or {}
        teams = row.get("teams", {}) or {}
        fid = fx.get("id")
        if fid is None:
            continue
        index[fid] = {
            "date": str(fx.get("date", ""))[:10],
            "home": (teams.get("home") or {}).get("name", "") or "",
            "away": (teams.get("away") or {}).get("name", "") or "",
        }

    records = []
    for row in (odds_payload or {}).get("response", []) or []:
        fid = (row.get("fixture") or {}).get("id")
        meta = index.get(fid)
        if not meta or not meta["home"] or not meta["away"]:
            continue
        buckets = {}  # market_side -> [odds across bookmakers]
        for book in row.get("bookmakers", []) or []:
            for bet in book.get("bets", []) or []:
                bet_name = bet.get("name", "")
                for val in bet.get("values", []) or []:
                    key = classify_bet(bet_name, val.get("value", ""), val.get("handicap"))
                    if not key:
                        continue
                    try:
                        odd = float(val.get("odd"))
                    except (TypeError, ValueError):
                        continue
                    if odd <= 1.0:
                        continue
                    buckets.setdefault(key, []).append(odd)
        if not buckets:
            continue
        records.append({
            "date": meta["date"],
            "home": meta["home"],
            "away": meta["away"],
            "home_norm": normalize_team(_resolve_alias(meta["home"])),
            "away_norm": normalize_team(_resolve_alias(meta["away"])),
            "odds": {k: round(_aggregate(v, agg), 3) for k, v in buckets.items()},
        })
    return records


# =============================================================================
# FETCH + CACHE
# =============================================================================
def _api_get(path: str, params: dict, timeout: int) -> dict | None:
    if not API_FOOTBALL_KEY:
        logger.warning("[odds] API_FOOTBALL_KEY not set — no live odds available")
        return None
    # Send both auth styles: a direct API-Sports subscription uses
    # x-apisports-key, while a RapidAPI subscription (the style fetch_results.py
    # already uses) uses x-rapidapi-key. API-Sports ignores the unused header.
    headers = {
        "x-apisports-key": API_FOOTBALL_KEY,
        "x-rapidapi-key": API_FOOTBALL_KEY,
        "x-rapidapi-host": "v3.football.api-sports.io",
    }
    try:
        resp = requests.get(
            f"{ODDS_API_URL}{path}",
            headers=headers,
            params=params,
            timeout=timeout,
        )
        if resp.status_code != 200:
            logger.warning("[odds] %s -> HTTP %s", path, resp.status_code)
            return None
        payload = resp.json()
        if payload.get("errors"):
            logger.warning("[odds] %s -> API errors: %s", path, payload["errors"])
            return None
        return payload
    except Exception as e:  # noqa: BLE001 - never let odds take the engine down
        logger.warning("[odds] %s failed: %s", path, e)
        return None


def _cache_path(date_str: str) -> Path:
    return Path(ODDS_CACHE_DIR) / f"{date_str}.json"


def fetch_odds_records(date_str: str, *, force: bool = False, agg: str = ODDS_BOOKMAKER_AGG):
    """Fetch (or read cached) odds records for one date."""
    cache_file = _cache_path(date_str)
    if cache_file.exists() and not force:
        try:
            return json.loads(cache_file.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            pass

    fixtures = _api_get("/fixtures", {"date": date_str}, ODDS_REQUEST_TIMEOUT)
    odds = _api_get("/odds", {"date": date_str}, ODDS_REQUEST_TIMEOUT)
    records = []
    if fixtures and odds:
        records = parse_odds(fixtures, odds, agg=agg)
        try:
            cache_file.parent.mkdir(parents=True, exist_ok=True)
            cache_file.write_text(json.dumps(records, ensure_ascii=False), encoding="utf-8")
        except OSError as e:
            logger.warning("[odds] could not cache %s: %s", date_str, e)
    else:
        logger.warning("[odds] no odds fetched for %s", date_str)
    return records


class OddsBook:
    """Lookup: ``odds_for(date, home, away, market_side)`` -> decimal odds | None."""

    def __init__(self, records=None, agg: str = ODDS_BOOKMAKER_AGG):
        self.agg = agg
        self._by_date: dict[str, list] = {}
        self._loaded_dates: set[str] = set()
        for rec in records or []:
            self._add(rec)

    def _add(self, rec):
        self._by_date.setdefault(rec.get("date", ""), []).append(rec)

    def add_records(self, records):
        for rec in records or []:
            self._add(rec)

    def _find(self, date_str, home, away):
        hn = normalize_team(_resolve_alias(home))
        an = normalize_team(_resolve_alias(away))
        if not hn or not an:
            return None
        candidates = []
        for rec in self._by_date.get(date_str, []):
            if teams_match(hn, rec["home_norm"]) and teams_match(an, rec["away_norm"]):
                candidates.append(rec)
        # Ambiguous or missing -> refuse (a wrong price is worse than no price).
        return candidates[0] if len(candidates) == 1 else None

    def odds_for(self, date_str, home, away, market_side):
        rec = self._find(date_str, home, away)
        if not rec:
            return None
        return (rec.get("odds") or {}).get(market_side)

    def odds_with_meta(self, date_str, home, away, market_side):
        """As ``odds_for`` but also returns the market-implied probability."""
        odds = self.odds_for(date_str, home, away, market_side)
        implied = implied_probability(odds) if odds else None
        return odds, (implied * 100.0 if implied is not None else None)

    def coverage(self):
        return {d: len(v) for d, v in self._by_date.items()}


def load_odds(dates, *, force=False, agg=ODDS_BOOKMAKER_AGG) -> OddsBook:
    """Build an OddsBook for the given dates. Never raises."""
    book = OddsBook(agg=agg)
    if not ODDS_ENABLED:
        logger.info("[odds] ODDS_ENABLED is False — value gate disabled")
        return book
    for date_str in dict.fromkeys(dates or []):
        try:
            book.add_records(fetch_odds_records(date_str, force=force, agg=agg))
            book._loaded_dates.add(date_str)
        except Exception as e:  # noqa: BLE001
            logger.warning("[odds] load failed for %s: %s", date_str, e)
    if book.coverage():
        logger.info("[odds] loaded coverage: %s", book.coverage())
    elif ODDS_ENABLED and ODDS_REQUIRE:
        # Engines redirect logging to *_errors.txt, so also print to stdout where
        # a human running run_local.bat will actually see it: an empty board here
        # is the gate working, not the pipeline breaking.
        msg = ("[value-gate] No live odds loaded — set API_FOOTBALL_KEY in .env. "
               "Strict mode (ODDS_REQUIRE=True) hides every pick until odds are available.")
        logger.warning(msg)
        print(msg, flush=True)
    return book


# =============================================================================
# GATE HELPER (used by all four engines)
# =============================================================================
def gate_items(items, book, market_side, extract, *, min_edge=None, require=None):
    """Filter ``items`` to those that clear the market price.

    ``extract(item)`` must return ``(date, home, away, model_prob_pct)``.

    * no odds for the fixture -> dropped when ``require`` (default
      ``ODDS_REQUIRE``), else kept;
    * odds present -> kept only when the model probability clears the market's
      implied probability by ``min_edge`` (default ``ODDS_MIN_EDGE_PCT``).
    """
    if not ODDS_ENABLED:
        return list(items)
    min_edge = ODDS_MIN_EDGE_PCT if min_edge is None else min_edge
    require = ODDS_REQUIRE if require is None else require
    kept = []
    for it in items:
        info = extract(it)
        if not info:
            if not require:
                kept.append(it)
            continue
        date_str, home, away, prob = info
        odds = book.odds_for(date_str, home, away, market_side)
        if odds is None:
            if not require:
                kept.append(it)
            continue
        if value_gate_passes(prob, odds, min_edge):
            annotate_pick(it, odds, prob)
            kept.append(it)
    return kept


def gate_buckets(buckets, book, market_side, extract, *, min_edge=None, require=None):
    """As ``gate_items`` but over a list of bucket lists (perfect/qualified/...).

    Returns a new list of buckets, each filtered the same way.
    """
    return [
        gate_items(b, book, market_side, extract, min_edge=min_edge, require=require)
        for b in buckets
    ]


def annotate_pick(item, odds, model_prob_pct):
    """Attach the real price + model edge to a pick dict (for reports/tracking).

    ``odds`` is decimal; edge is model probability minus market-implied
    probability, in percentage points (the quantity the gate tests).
    """
    if not isinstance(item, dict):
        return item
    implied = implied_probability(odds)
    edge_pct = None
    if implied is not None and model_prob_pct is not None:
        edge_pct = round(model_prob_pct - implied * 100.0, 2)
    item["odds"] = odds
    item["implied_prob"] = round(implied * 100.0, 2) if implied is not None else None
    item["edge_pct"] = edge_pct
    return item


def main():
    import argparse
    logging.basicConfig(level=logging.INFO, format="%(message)s")
    p = argparse.ArgumentParser(description="API-Football odds inspector / cache warmer")
    p.add_argument("date", nargs="?", default=datetime.now().strftime("%Y-%m-%d"))
    p.add_argument("--force", action="store_true", help="ignore the on-disk cache")
    p.add_argument("--dump", action="store_true", help="print parsed per-fixture odds")
    args = p.parse_args()

    if not API_FOOTBALL_KEY:
        print("API_FOOTBALL_KEY is not set — cannot fetch live odds.")
        return
    records = fetch_odds_records(args.date, force=args.force)
    print(f"{len(records)} fixtures with odds on {args.date}")
    market_counts = {}
    for rec in records:
        for k in rec["odds"]:
            market_counts[k] = market_counts.get(k, 0) + 1
    print(f"market coverage: {market_counts}")
    if args.dump:
        for rec in records:
            print(f"  {rec['date']}  {rec['home']} vs {rec['away']}  {rec['odds']}")


if __name__ == "__main__":
    main()
