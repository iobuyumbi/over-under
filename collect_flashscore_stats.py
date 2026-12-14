#!/usr/bin/env python3
"""
FLASHSCORE SHOT-STATS COLLECTOR
===============================
Accumulates per-match statistics (possession, total shots, shots on target,
shots off target, corners, cards, offsides, fouls) from Flashscore's public
feed for every finished match, so a later analysis layer can build shot-based
xG proxies and an over/under-performance ("luck") signal.

Why a collector instead of a scraper: the per-match stats endpoint answers for
any match id, but the day feed that reveals those ids only reaches back about a
week.  History therefore has to be accumulated going forward, not backfilled.

Additive and standalone: it only WRITES to its own store and never touches the
prediction, settlement, or reporting paths.  Re-running is safe -- matches are
keyed by Flashscore id and already-stored ids are skipped unless --refresh.
"""

import argparse
import json
import logging
import sqlite3
import time
from datetime import datetime, timedelta

from fetch_results import (
    FLASHSCORE_HEADERS,
    FLASHSCORE_FEED_URL,
    FLASHSCORE_MAX_DAYS_BACK,
    get_cache,
    set_cache,
)

logger = logging.getLogger(__name__)
logging.basicConfig(level=logging.INFO)

STATS_DB = "flashscore_stats.db"
STATS_FEED_URL = "https://global.flashscore.ninja/2/x/feed/df_st_1_{match_id}"
REQUEST_TIMEOUT = 12  # seconds; bounds one slow request so it can't stall the run

_session = None


def _get_session():
    """One keep-alive session reused across every request in the run.

    Reusing the connection skips a fresh TCP/TLS handshake per match, which is
    the bulk of the per-request cost when a busy day needs ~900 fetches.
    """
    global _session
    if _session is None:
        import requests
        _session = requests.Session()
    return _session


# =============================================================================
# FEED PARSING
# =============================================================================
def parse_fields(block):
    """Decode one feed record (``CODE¬value`` pairs) into a dict."""
    fields = {}
    for pair in block.split("\u00ac"):
        if "\u00f7" in pair:
            code, _, value = pair.partition("\u00f7")
            fields[code] = value
    return fields


def _to_int(value):
    try:
        return int(str(value).strip())
    except (TypeError, ValueError):
        return None


def _stat_value(value):
    """Stat cells arrive as bare ints or percentages (``58%``)."""
    text = str(value or "").strip().rstrip("%")
    try:
        return int(text)
    except ValueError:
        return text


def parse_day_feed(text):
    """Every finished-or-not card in a day feed, with its league carried down.

    The league name (``ZA``) appears once per league group, so it is carried
    forward onto the match records below it.
    """
    matches = []
    league = ""
    for block in text.split("~"):
        f = parse_fields(block)
        if f.get("ZA"):
            league = f["ZA"]
        match_id = f.get("AA")
        home = f.get("AE")
        away = f.get("AF")
        if not (match_id and home and away):
            continue
        matches.append({
            "match_id": match_id,
            "league": f.get("ZA") or league,
            "home_team": home,
            "away_team": away,
            "home_goals": _to_int(f.get("AG")),
            "away_goals": _to_int(f.get("AH")),
            "status": f.get("AB"),
        })
    return matches


def parse_stats(text):
    """Per-period stat table: ``{"Match": {"Total shots": (20, 5), ...}}``.

    ``SE`` starts a period (Match / 1st Half / 2nd Half); each stat row is
    ``SD`` (code) + ``SG`` (name) + ``SH`` (home) + ``SI`` (away).  Rows repeat
    across display groups ("Top stats" mirrors "Shots"), so keying by name
    keeps the last value and drops duplicates.
    """
    periods = {}
    period = "Match"
    for block in text.split("~"):
        f = parse_fields(block)
        if "SE" in f:
            period = f["SE"]
            periods.setdefault(period, {})
            continue
        name = f.get("SG")
        if not name or "SH" not in f or "SI" not in f:
            continue
        periods.setdefault(period, {})[name] = (
            _stat_value(f["SH"]),
            _stat_value(f["SI"]),
        )
    return periods


# =============================================================================
# FETCHING (cached, so re-runs inside the TTL cost no network)
# =============================================================================
def fetch_day_cards(offset):
    """Day cards for ``offset`` days from today (0 = today, -1 = yesterday)."""
    cache_key = f"flashscore_cards_{offset}"
    cached = get_cache(cache_key)
    if cached is not None:
        return cached
    resp = _get_session().get(
        FLASHSCORE_FEED_URL.format(day=offset), headers=FLASHSCORE_HEADERS,
        timeout=REQUEST_TIMEOUT,
    )
    resp.raise_for_status()
    cards = parse_day_feed(resp.text)
    set_cache(cache_key, cards)
    return cards


def fetch_match_stats(match_id):
    """Parsed per-period stats for one match, or ``{}`` when none are served."""
    cache_key = f"flashscore_stats_{match_id}"
    cached = get_cache(cache_key)
    if cached is not None:
        return cached
    resp = _get_session().get(
        STATS_FEED_URL.format(match_id=match_id), headers=FLASHSCORE_HEADERS,
        timeout=REQUEST_TIMEOUT,
    )
    if resp.status_code != 200 or resp.text.strip() in ("", "0"):
        stats = {}
    else:
        stats = parse_stats(resp.text)
    set_cache(cache_key, stats)
    return stats


# =============================================================================
# STORE
# =============================================================================
def open_db(path=STATS_DB):
    # WAL lets a reader (an ad-hoc query, a second run) work while a writer is
    # appending, and the busy timeout waits out the brief writer-vs-writer
    # windows instead of raising "database is locked".
    conn = sqlite3.connect(path, timeout=30)
    conn.execute("PRAGMA busy_timeout = 30000")
    try:
        conn.execute("PRAGMA journal_mode = WAL")
    except sqlite3.OperationalError:
        pass
    conn.execute("""
        CREATE TABLE IF NOT EXISTS match_stats (
            match_id    TEXT PRIMARY KEY,
            date        TEXT,
            league      TEXT,
            home_team   TEXT,
            away_team   TEXT,
            home_goals  INTEGER,
            away_goals  INTEGER,
            stats_json  TEXT,
            collected_at TEXT
        )
    """)
    conn.commit()
    return conn


def stored_ids(conn):
    return {row[0] for row in conn.execute("SELECT match_id FROM match_stats")}


def store_match(conn, date_str, card, stats):
    conn.execute(
        "REPLACE INTO match_stats VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            card["match_id"],
            date_str,
            card.get("league", ""),
            card.get("home_team", ""),
            card.get("away_team", ""),
            card.get("home_goals"),
            card.get("away_goals"),
            json.dumps(stats),
            datetime.now().isoformat(timespec="seconds"),
        ),
    )


# =============================================================================
# MAIN
# =============================================================================
def collect(days=3, delay=0.2, refresh=False, max_per_day=0, max_seconds=240):
    conn = open_db()
    known = stored_ids(conn)
    total_new = total_seen = total_errors = 0
    started = time.time()

    offsets = range(-(days - 1), 1)  # e.g. days=3 -> -2, -1, 0
    for offset in offsets:
        if offset < -FLASHSCORE_MAX_DAYS_BACK:
            continue
        if time.time() - started >= max_seconds:
            print(f"  time budget ({max_seconds}s) reached; stopping cleanly")
            break
        date_str = (datetime.now().date() + timedelta(days=offset)).isoformat()
        try:
            cards = fetch_day_cards(offset)
        except Exception as e:
            logger.warning(f"[stats] day {date_str} feed failed: {e}")
            continue

        finished = [c for c in cards if c["status"] == "3"]
        pending = [c for c in finished if refresh or c["match_id"] not in known]
        if max_per_day:
            pending = pending[:max_per_day]

        new = 0
        for i, card in enumerate(pending, 1):
            if time.time() - started >= max_seconds:
                print(f"  {date_str}: time budget ({max_seconds}s) reached mid-day; stopping cleanly")
                break
            try:
                stats = fetch_match_stats(card["match_id"])
            except Exception as e:
                # One slow/broken match must never stall or abort the whole run.
                total_errors += 1
                logger.debug(f"[stats] {card['match_id']} failed: {e}")
                continue
            if not stats:
                continue
            store_match(conn, date_str, card, stats)
            known.add(card["match_id"])
            new += 1
            # Commit in batches: a short write transaction keeps the DB open to
            # any concurrent reader instead of holding one lock across a whole
            # day of matches.
            if new % 50 == 0:
                conn.commit()
            # Progress every 25 checked matches, so a long day never looks frozen.
            if i % 25 == 0:
                print(f"  {date_str}: {i}/{len(pending)} checked, {new} new, "
                      f"{time.time() - started:.0f}s elapsed")
            time.sleep(delay)

        conn.commit()
        total_seen += len(finished)
        total_new += new
        print(f"  {date_str}: {new} new / {len(finished)} finished")

    count, first, last = conn.execute(
        "SELECT COUNT(*), MIN(date), MAX(date) FROM match_stats"
    ).fetchone()
    conn.close()
    print(f"\nStored {total_new} new match-stat rows ({total_seen} finished seen).")
    if total_errors:
        print(f"  ({total_errors} match request(s) failed and were skipped)")
    if time.time() - started >= max_seconds:
        print("  (time budget reached - re-run to continue; stored matches are skipped next time)")
    print(f"Store now holds {count} matches ({first} .. {last}) in {STATS_DB}.")


def main():
    parser = argparse.ArgumentParser(description="Collect Flashscore shot stats.")
    parser.add_argument("--days", type=int, default=3,
                        help="recent days to collect, today backwards (default 3)")
    parser.add_argument("--delay", type=float, default=0.2,
                        help="seconds between per-match requests (default 0.2)")
    parser.add_argument("--refresh", action="store_true",
                        help="re-fetch matches already stored")
    parser.add_argument("--max-per-day", type=int, default=0,
                        help="cap matches per day, 0 = no cap (default 0)")
    parser.add_argument("--max-seconds", type=int, default=240,
                        help="wall-clock budget for the whole step in seconds "
                             "(default 240); stops cleanly when reached so the "
                             "pipeline never appears to hang")
    args = parser.parse_args()
    collect(days=args.days, delay=args.delay,
            refresh=args.refresh, max_per_day=args.max_per_day,
            max_seconds=args.max_seconds)


if __name__ == "__main__":
    main()
