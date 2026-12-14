#!/usr/bin/env python3
"""
BASKETBALL DATA LAYER
=====================
Shared by the basketball Home Win and 4th-Quarter-Under engines.

Data source: Flashscore's free, key-less day feed for basketball
(sport id = 3).  The feed URL pattern is
    https://global.flashscore.ninja/2/x/feed/f_3_{day}_3_en_1
where {day} is the offset from today (0 = today, -1 = yesterday, ...).
It serves roughly the last 8 days.

Key fields (records split by '~', fields by '¬', each field "CODE÷value"):
  ZA  league name            JA  home team id        JB  away team id
  AA  match id               AD  unix timestamp
  AE  home team              AF  away team
  AG  home final score       AH  away final score
  BA  home Q1 score          BB  away Q1 score
  BC  home Q2                BD  away Q2
  BE  home Q3                BF  away Q3
  BG  home Q4                BH  away Q4
  AB  status (3 = finished)

Because the day feed only reaches back ~8 days, team form is accumulated
forward into a local SQLite store (basketball_results.db) exactly the way
collect_flashscore_stats.py accumulates shot stats.  Re-running is safe:
matches are keyed by Flashscore id and already-stored rows are skipped.
"""

import json
import logging
import sqlite3
import time
from datetime import datetime, timedelta

import requests

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Feed config
# ---------------------------------------------------------------------------
BBALL_FEED_URL = "https://global.flashscore.ninja/2/x/feed/f_3_{day}_3_en_1"
BBALL_MAX_DAYS_BACK = 8
BBALL_CACHE_DB = "basketball_cache.db"
BBALL_RESULTS_DB = "basketball_results.db"
REQUEST_TIMEOUT = 12

BBALL_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/136.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.flashscore.com/",
    "Origin": "https://www.flashscore.com",
    "x-fsign": "SW9D1eZo",
}

# Major basketball leagues we want picks from.  The feed's ZA field is
# "COUNTRY: League".  Each entry is a case-insensitive substring that must
# appear in the full "COUNTRY: League" string.  Ambiguous tokens (NBL, LNB,
# BBL, Serie A, Super League) are qualified with their country so we do not
# accidentally pull in Bulgaria's NBL, Chile's LNB, etc.
MAJOR_BBALL_LEAGUES = (
    # International / continental
    "euroleague", "eurocup", "champions league",
    # USA
    "usa: nba", "usa: ncaa", "usa: nba g league", "usa: wnba",
    # Spain
    "spain: liga acb", "spain: liga endesa",
    # Italy
    "italy: serie a", "italy: legabasket",
    # Germany
    "germany: bbl",
    # France
    "france: lnb", "france: pro a",
    # Australia
    "australia: nbl",
    # China
    "china: cba",
    # Turkey
    "turkey: bsl", "turkey: super league",
    # Greece
    "greece: gbl", "greece: basket league",
    # Russia
    "russia: vtb",
    # Israel
    "israel: bsl", "israel: winner league",
    # Argentina
    "argentina: liga a", "argentina: lnb",
    # Lithuania
    "lithuania: lkl",
    # Adriatic
    "aba league", "adriatic",
)

_session = None


def _get_session():
    global _session
    if _session is None:
        _session = requests.Session()
    return _session


# ---------------------------------------------------------------------------
# Feed parsing
# ---------------------------------------------------------------------------
def parse_fields(block):
    """Decode one feed record into a dict of CODE -> value."""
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


def parse_day_feed(text):
    """Every card in a day feed, with league carried down and quarter scores.

    Returns a list of match dicts.  Only cards with both team names are kept.
    League (ZA) appears once per league group, so it is carried forward onto
    the match records below it.
    """
    matches = []
    league = ""
    league_url = ""
    for block in text.split("~"):
        f = parse_fields(block)
        if f.get("ZA"):
            league = f["ZA"]
        if f.get("ZL"):
            league_url = f["ZL"]
        match_id = f.get("AA")
        home = f.get("AE")
        away = f.get("AF")
        if not (match_id and home and away):
            continue
        ts = _to_int(f.get("AD"))
        matches.append({
            "match_id": match_id,
            "league": f.get("ZA") or league,
            "league_url": f.get("ZL") or league_url,
            "home_team": home,
            "away_team": away,
            "home_team_id": f.get("JA"),
            "away_team_id": f.get("JB"),
            "timestamp": ts,
            "date": (datetime.fromtimestamp(ts).strftime("%Y-%m-%d")
                     if ts else None),
            "home_score": _to_int(f.get("AG")),
            "away_score": _to_int(f.get("AH")),
            "q1_home": _to_int(f.get("BA")),
            "q1_away": _to_int(f.get("BB")),
            "q2_home": _to_int(f.get("BC")),
            "q2_away": _to_int(f.get("BD")),
            "q3_home": _to_int(f.get("BE")),
            "q3_away": _to_int(f.get("BF")),
            "q4_home": _to_int(f.get("BG")),
            "q4_away": _to_int(f.get("BH")),
            "status": f.get("AB"),
        })
    return matches


# ---------------------------------------------------------------------------
# Fetching (cached)
# ---------------------------------------------------------------------------
def _cache_get(key):
    try:
        conn = sqlite3.connect(BBALL_CACHE_DB)
        c = conn.cursor()
        c.execute("CREATE TABLE IF NOT EXISTS cache "
                  "(key TEXT PRIMARY KEY, data TEXT, timestamp REAL)")
        c.execute("SELECT data, timestamp FROM cache WHERE key = ?", (key,))
        row = c.fetchone()
        conn.close()
        if row and (time.time() - row[1] < 12 * 3600):
            return json.loads(row[0])
    except Exception as e:
        logger.warning("bball cache read error: %s", e)
    return None


def _cache_set(key, data):
    try:
        conn = sqlite3.connect(BBALL_CACHE_DB)
        c = conn.cursor()
        c.execute("CREATE TABLE IF NOT EXISTS cache "
                  "(key TEXT PRIMARY KEY, data TEXT, timestamp REAL)")
        c.execute("REPLACE INTO cache VALUES (?, ?, ?)",
                  (key, json.dumps(data, default=str), time.time()))
        conn.commit()
        conn.close()
    except Exception as e:
        logger.warning("bball cache write error: %s", e)


def fetch_day_cards(offset, use_cache=True):
    """Day cards for `offset` days from today (0 = today, -1 = yesterday)."""
    cache_key = f"bball_cards_{offset}"
    if use_cache:
        cached = _cache_get(cache_key)
        if cached is not None:
            return cached
    resp = _get_session().get(
        BBALL_FEED_URL.format(day=offset), headers=BBALL_HEADERS,
        timeout=REQUEST_TIMEOUT,
    )
    resp.raise_for_status()
    cards = parse_day_feed(resp.text)
    _cache_set(cache_key, cards)
    return cards


# ---------------------------------------------------------------------------
# League filtering
# ---------------------------------------------------------------------------
def is_major_league(league_name):
    """True when the league is one of the major basketball competitions."""
    if not league_name:
        return False
    text = league_name.lower()
    return any(keyword in text for keyword in MAJOR_BBALL_LEAGUES)


def filter_major_leagues(cards):
    return [c for c in cards if is_major_league(c.get("league", ""))]


# ---------------------------------------------------------------------------
# Local results store (accumulates team-form history)
# ---------------------------------------------------------------------------
def open_results_db(path=BBALL_RESULTS_DB):
    conn = sqlite3.connect(path, timeout=30)
    conn.execute("PRAGMA busy_timeout = 30000")
    try:
        conn.execute("PRAGMA journal_mode = WAL")
    except sqlite3.OperationalError:
        pass
    conn.execute("""
        CREATE TABLE IF NOT EXISTS bball_results (
            match_id      TEXT PRIMARY KEY,
            date          TEXT,
            league        TEXT,
            home_team     TEXT,
            away_team     TEXT,
            home_team_id  TEXT,
            away_team_id  TEXT,
            home_score    INTEGER,
            away_score    INTEGER,
            q1_home       INTEGER,
            q1_away       INTEGER,
            q2_home       INTEGER,
            q2_away       INTEGER,
            q3_home       INTEGER,
            q3_away       INTEGER,
            q4_home       INTEGER,
            q4_away       INTEGER,
            collected_at  TEXT
        )
    """)
    conn.execute("CREATE INDEX IF NOT EXISTS idx_bball_home_id "
                 "ON bball_results(home_team_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_bball_away_id "
                 "ON bball_results(away_team_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_bball_date "
                 "ON bball_results(date)")
    conn.commit()
    return conn


def stored_ids(conn):
    return {row[0] for row in conn.execute("SELECT match_id FROM bball_results")}


def store_match(conn, card):
    conn.execute(
        "REPLACE INTO bball_results VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
        (
            card["match_id"],
            card.get("date"),
            card.get("league", ""),
            card.get("home_team", ""),
            card.get("away_team", ""),
            card.get("home_team_id"),
            card.get("away_team_id"),
            card.get("home_score"),
            card.get("away_score"),
            card.get("q1_home"),
            card.get("q1_away"),
            card.get("q2_home"),
            card.get("q2_away"),
            card.get("q3_home"),
            card.get("q3_away"),
            card.get("q4_home"),
            card.get("q4_away"),
            datetime.now().isoformat(timespec="seconds"),
        ),
    )


def collect_results(days=8, delay=0.05, refresh=False):
    """Fetch finished matches from the last `days` and store them locally.

    This is the team-form data source.  It is additive: already-stored match
    ids are skipped (unless refresh=True).  Run once per day to grow history.
    """
    conn = open_results_db()
    known = stored_ids(conn)
    total_new = 0
    offsets = range(-(days - 1), 1)
    for offset in offsets:
        if offset < -BBALL_MAX_DAYS_BACK:
            continue
        date_str = (datetime.now().date() + timedelta(days=offset)).isoformat()
        try:
            cards = fetch_day_cards(offset)
        except Exception as e:
            logger.warning("[bball] day %s feed failed: %s", date_str, e)
            continue
        finished = [c for c in cards if c.get("status") == "3"
                    and c.get("home_score") is not None
                    and c.get("away_score") is not None]
        new = 0
        for card in finished:
            if not refresh and card["match_id"] in known:
                continue
            store_match(conn, card)
            known.add(card["match_id"])
            new += 1
            if new % 100 == 0:
                conn.commit()
            time.sleep(delay)
        conn.commit()
        total_new += new
        print(f"  [bball] {date_str}: {new} new / {len(finished)} finished")

    count, first, last = conn.execute(
        "SELECT COUNT(*), MIN(date), MAX(date) FROM bball_results"
    ).fetchone()
    conn.close()
    print(f"[bball] Stored {total_new} new rows. Store now holds "
          f"{count} matches ({first} .. {last}).")


# ---------------------------------------------------------------------------
# Team-form queries
# ---------------------------------------------------------------------------
def _normalize_name(name):
    """Lowercase, strip punctuation and collapse spaces for name matching."""
    import re
    name = str(name or "").lower()
    name = re.sub(r"[^a-z0-9\s]", "", name)
    name = re.sub(r"\s+", " ", name).strip()
    return name


def _team_games(conn, team_id=None, team_name=None, venue=None, limit=20):
    """Recent finished games for a team, newest first.

    Looks up by team_id first; if that yields nothing (Flashscore team ids are
    not stable across days for some leagues), falls back to a normalized name
    match on home_team / away_team.

    venue: None (any), 'home', or 'away'.
    Returns a list of dicts with the team's perspective:
        pts_for, pts_against, result ('W'/'L'), q4_for, q4_against, date,
        opponent_id, league
    """
    if not team_id and not team_name:
        return []

    base = ("SELECT date, league, home_team, away_team, "
            "home_team_id, away_team_id, "
            "home_score, away_score, q4_home, q4_away "
            "FROM bball_results "
            "WHERE home_score IS NOT NULL AND away_score IS NOT NULL ")

    rows = []

    # Try team_id first.
    if team_id:
        if venue is None:
            where = "AND (home_team_id = ? OR away_team_id = ?) "
            params = (team_id, team_id)
        elif venue == "home":
            where = "AND home_team_id = ? "
            params = (team_id,)
        else:
            where = "AND away_team_id = ? "
            params = (team_id,)
        cur = conn.execute(base + where + "ORDER BY date DESC LIMIT ?",
                           params + (limit,))
        rows = cur.fetchall()

    # Fall back to normalized name match.
    if not rows and team_name:
        norm = _normalize_name(team_name)
        cur = conn.execute(base + "ORDER BY date DESC")
        for r in cur.fetchall():
            ht, at = r[2], r[3]
            h_norm = _normalize_name(ht)
            a_norm = _normalize_name(at)
            if venue == "home" and h_norm != norm:
                continue
            if venue == "away" and a_norm != norm:
                continue
            if venue is None and h_norm != norm and a_norm != norm:
                continue
            rows.append(r)
            if len(rows) >= limit:
                break

    return _rows_to_team_perspective(rows, team_id=team_id, team_name=team_name)


def _rows_to_team_perspective(rows, team_id=None, team_name=None):
    norm = _normalize_name(team_name) if team_name else None
    out = []
    for (date, league, ht, at, hid, aid, hs, as_, q4h, q4a) in rows:
        if team_id is not None:
            is_home = (hid == team_id)
        elif norm is not None:
            is_home = (_normalize_name(ht) == norm)
        else:
            is_home = True
        pts_for = hs if is_home else as_
        pts_against = as_ if is_home else hs
        out.append({
            "date": date,
            "league": league,
            "is_home": is_home,
            "pts_for": pts_for,
            "pts_against": pts_against,
            "result": "W" if pts_for > pts_against else "L",
            "q4_for": q4h if is_home else q4a,
            "q4_against": q4a if is_home else q4h,
            "opponent_id": at if is_home else ht,
        })
    return out


def team_form(conn, team_id=None, team_name=None, venue=None, games=10):
    """Recent form summary for a team.

    Looks up by team_id first, falling back to team_name (Flashscore ids are
    not always stable across days).  Returns a dict with:
        games, n, wins, losses, win_pct, avg_pts_for, avg_pts_against,
        avg_point_diff, avg_q4_for, avg_q4_against, avg_q4_total
    """
    games_list = _team_games(conn, team_id=team_id, team_name=team_name,
                             venue=venue, limit=games)
    n = len(games_list)
    if not n:
        return {"games": [], "n": 0, "wins": 0, "losses": 0, "win_pct": None,
                "avg_pts_for": None, "avg_pts_against": None,
                "avg_point_diff": None, "avg_q4_for": None,
                "avg_q4_against": None, "avg_q4_total": None}
    wins = sum(1 for g in games_list if g["result"] == "W")
    losses = n - wins
    pf = [g["pts_for"] for g in games_list if g["pts_for"] is not None]
    pa = [g["pts_against"] for g in games_list if g["pts_against"] is not None]
    q4f = [g["q4_for"] for g in games_list if g["q4_for"] is not None]
    q4a = [g["q4_against"] for g in games_list if g["q4_against"] is not None]
    return {
        "games": games_list,
        "n": n,
        "wins": wins,
        "losses": losses,
        "win_pct": wins / n if n else None,
        "avg_pts_for": (sum(pf) / len(pf)) if pf else None,
        "avg_pts_against": (sum(pa) / len(pa)) if pa else None,
        "avg_point_diff": ((sum(pf) - sum(pa)) / len(pf)) if pf else None,
        "avg_q4_for": (sum(q4f) / len(q4f)) if q4f else None,
        "avg_q4_against": (sum(q4a) / len(q4a)) if q4a else None,
        "avg_q4_total": ((sum(q4f) + sum(q4a)) / len(q4f)) if q4f else None,
    }


def league_ave(conn, league, limit=400):
    """League-wide average points per game (both teams) and avg Q4 total.

    Used as a shrinkage baseline so thin team samples regress toward the
    league norm instead of looking like outliers.
    """
    cur = conn.execute(
        "SELECT home_score, away_score, q4_home, q4_away "
        "FROM bball_results "
        "WHERE league = ? AND home_score IS NOT NULL "
        "ORDER BY date DESC LIMIT ?",
        (league, limit),
    )
    rows = cur.fetchall()
    if not rows:
        return {"n": 0, "avg_total": None, "avg_q4_total": None}
    totals = [h + a for (h, a, _, _) in rows
              if h is not None and a is not None]
    q4s = [qh + qa for (_, _, qh, qa) in rows
           if qh is not None and qa is not None]
    return {
        "n": len(rows),
        "avg_total": (sum(totals) / len(totals)) if totals else None,
        "avg_q4_total": (sum(q4s) / len(q4s)) if q4s else None,
    }


# ---------------------------------------------------------------------------
# CLI: accumulate results (run daily)
# ---------------------------------------------------------------------------
def main():
    import argparse
    logging.basicConfig(level=logging.INFO,
                        format="%(asctime)s %(levelname)s %(message)s")
    parser = argparse.ArgumentParser(
        description="Accumulate basketball results for team-form history.")
    parser.add_argument("--days", type=int, default=8,
                        help="recent days to collect (default 8, max 8)")
    parser.add_argument("--delay", type=float, default=0.05,
                        help="seconds between stores (default 0.05)")
    parser.add_argument("--refresh", action="store_true",
                        help="re-store matches already in the DB")
    args = parser.parse_args()
    collect_results(days=min(args.days, BBALL_MAX_DAYS_BACK),
                    delay=args.delay, refresh=args.refresh)


if __name__ == "__main__":
    main()
