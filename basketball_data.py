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
    # --- Continental club competitions ---
    "euroleague", "eurocup", "europe: champions league",
    "champions league americas", "aba league", "adriatic",
    "bnxt league", "latvian-estonian",
    # --- USA ---
    "usa: nba", "usa: ncaa", "usa: nba g league",
    # --- Top European domestic leagues ---
    "spain: acb", "spain: liga acb", "spain: liga endesa",
    "italy: lega a", "italy: legabasket",
    "germany: bbl",
    "france: lnb", "france: pro a", "france: betclic",
    "turkey: super lig", "turkey: bsl",
    "greece: basket league", "greece: gbl",
    "russia: vtb",
    "israel: super league", "israel: winner league",
    "poland: basket liga",
    "lithuania: lkl",
    "czech republic: nbl",
    "hungary: nb i. a",
    "sweden: basketligan",
    "finland: korisliiga",
    "croatia: premijer liga",
    "slovenia: liga otp banka",
    "romania: divizia a",
    "bulgaria: nbl",
    "ukraine: fbu superleague",
    "austria: superliga",
    "portugal: lpb",
    "denmark: basketligaen",
    "norway: blno",
    "iceland: premier league",
    "united kingdom: slb",
    # --- Asia / Oceania ---
    "china: cba", "japan: b.league", "south korea: kbl",
    "lebanon: division 1",
    "australia: nbl",
    # --- Americas ---
    "argentina: liga a", "brazil: nbb", "uruguay: liga uruguaya",
    "chile: lnb",
    # --- Women's top leagues (top division only) ---
    "china: wcba", "japan: w league", "south korea: wkbl",
    "spain: liga femenina", "italy: serie a1 women",
    "france: lfb", "germany: dbbl",
    "turkey: kbsl", "greece: wbl",
    "russia: premier league women",
    "israel: wbl", "czech republic: zbl",
    "slovenia: 1. skl", "romania: liga national",
    "ukraine: superleague women", "portugal: lfb",
    "belgium: top division", "netherlands: wbl",
    "lithuania: moteru lyga", "slovakia: extraliga",
    "kosovo: superliga", "belarus: premier league women",
    "bosnia", "north macedonia: prva liga women",
    "new zealand: tauihi", "argentina: liga femenina women",
    "australia: wnbl",
)

# Competitions to drop even when a broad whitelist key above would match them.
# Women's leagues are intentionally kept; this only prunes youth and 3x3.
BBALL_EXCLUDED_LEAGUES = ("u21", "espoirs", "youth", "3x3")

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
def _cache_get(key, ttl=12 * 3600):
    try:
        conn = sqlite3.connect(BBALL_CACHE_DB)
        c = conn.cursor()
        c.execute("CREATE TABLE IF NOT EXISTS cache "
                  "(key TEXT PRIMARY KEY, data TEXT, timestamp REAL)")
        c.execute("SELECT data, timestamp FROM cache WHERE key = ?", (key,))
        row = c.fetchone()
        conn.close()
        if row and (time.time() - row[1] < ttl):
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
    # Key the cache by the CALENDAR DATE the offset resolves to, not the offset
    # itself.  Offset -1 names a different date every day, so an offset-keyed
    # entry kept serving the *previous* day's card for up to 12h after midnight
    # -- which is why finished scores for the most recent day went missing and
    # basketball picks silently stayed "pending" at settlement time.
    date_str = (datetime.now().date() + timedelta(days=offset)).isoformat()
    cache_key = f"bball_cards_{date_str}"
    # The two most recent days are still filling in (late games finish
    # overnight), so only trust a 30-minute-old snapshot for them; older days
    # are settled and can keep the long TTL.
    ttl = 30 * 60 if offset >= -1 else 12 * 3600
    if use_cache:
        cached = _cache_get(cache_key, ttl=ttl)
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
    """True when the league is one of the major senior men's competitions."""
    if not league_name:
        return False
    text = league_name.lower()
    if any(bad in text for bad in BBALL_EXCLUDED_LEAGUES):
        return False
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

    Flashscore team ids are not stable: the same club turns up under several
    ids across days (in the current store 943 of 2505 teams carry more than
    one), so an id-only lookup silently finds nothing for a large share of
    teams.  Rows are therefore collected by id *and* by normalized team name
    and merged, whichever identifier the feed happened to use.

    venue: None (any), 'home', or 'away'.
    Returns a list of dicts with the team's perspective:
        pts_for, pts_against, result ('W'/'L'), q4_for, q4_against, date,
        opponent_id, league
    """
    if not team_id and not team_name:
        return []

    base = ("SELECT date, league, home_team, away_team, "
            "home_team_id, away_team_id, "
            "home_score, away_score, "
            "q1_home, q1_away, q2_home, q2_away, q3_home, q3_away, "
            "q4_home, q4_away "
            "FROM bball_results "
            "WHERE home_score IS NOT NULL AND away_score IS NOT NULL ")

    rows = []
    seen = set()

    def _add(fetched):
        for r in fetched:
            key = (r[0], r[2], r[3])
            if key in seen:
                continue
            seen.add(key)
            rows.append(r)

    # By team_id.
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
        _add(conn.execute(base + where + "ORDER BY date DESC LIMIT ?",
                          params + (limit,)).fetchall())

    # By normalized name, so an id that the feed has since rotated still
    # resolves to the club's history.
    if team_name:
        norm = _normalize_name(team_name)
        for r in conn.execute(base + "ORDER BY date DESC").fetchall():
            h_norm = _normalize_name(r[2])
            a_norm = _normalize_name(r[3])
            if venue == "home" and h_norm != norm:
                continue
            if venue == "away" and a_norm != norm:
                continue
            if venue is None and h_norm != norm and a_norm != norm:
                continue
            _add([r])
            if len(rows) >= limit:
                break

    rows.sort(key=lambda r: r[0] or "", reverse=True)
    return _rows_to_team_perspective(rows[:limit], team_id=team_id,
                                     team_name=team_name)


def _quarters_valid(final, q1, q2, q3, q4):
    """True when four real quarter scores are present and sum to the final.

    A quarter is essentially never scoreless, and a finished game's four
    quarters must add up to the final score.  Some competitions (notably NCAA
    men's, which the day feed delivers as two HALVES) fail this second test in
    a way a plain sum cannot catch, because [0, H1, 0, H2] still sums to the
    final; those are rejected by _is_halves() as well.
    """
    if None in (q1, q2, q3, q4):
        return False
    return q1 + q2 + q3 + q4 == final


def _is_halves(q1_home, q1_away, q3_home, q3_away):
    """True when a record is stored as two halves rather than four quarters.

    A real game never leaves BOTH the 1st and 3rd quarters empty on BOTH sides;
    that pattern only appears when the feed's "quarters" are actually two
    halves (q2/q4 hold the halves, q1/q3 are blank).
    """
    return (q1_home in (0, None) and q1_away in (0, None)
            and q3_home in (0, None) and q3_away in (0, None))


def _rows_to_team_perspective(rows, team_id=None, team_name=None):
    norm = _normalize_name(team_name) if team_name else None
    out = []
    for (date, league, ht, at, hid, aid, hs, as_,
         q1h, q1a, q2h, q2a, q3h, q3a, q4h, q4a) in rows:
        h_norm = _normalize_name(ht)
        a_norm = _normalize_name(at)
        # Whichever identifier selected this row decides which side we are.
        if team_id is not None and (hid == team_id or aid == team_id):
            is_home = (hid == team_id)
        elif norm is not None and (h_norm == norm or a_norm == norm):
            is_home = (h_norm == norm)
        else:
            is_home = True
        pts_for = hs if is_home else as_
        pts_against = as_ if is_home else hs
        # Quarter scores only feed the Q4 averages when they are real quarters;
        # a halves competition would otherwise contribute a ~2x "Q4" value.
        halves = _is_halves(q1h, q1a, q3h, q3a)
        home_q4_ok = _quarters_valid(hs, q1h, q2h, q3h, q4h) and not halves
        away_q4_ok = _quarters_valid(as_, q1a, q2a, q3a, q4a) and not halves
        for_ok = home_q4_ok if is_home else away_q4_ok
        against_ok = away_q4_ok if is_home else home_q4_ok
        out.append({
            "date": date,
            "league": league,
            "is_home": is_home,
            "pts_for": pts_for,
            "pts_against": pts_against,
            "result": "W" if pts_for > pts_against else "L",
            "q4_for": (q4h if is_home else q4a) if for_ok else None,
            "q4_against": (q4a if is_home else q4h) if against_ok else None,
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
    league norm instead of looking like outliers.  The Q4 total only counts
    games whose stored quarter scores are real quarters (see
    ``_quarters_valid`` / ``_is_halves``); a halves competition is excluded so
    its ~2x "Q4" cannot inflate the baseline.
    """
    cur = conn.execute(
        "SELECT home_score, away_score, "
        "q1_home, q1_away, q2_home, q2_away, q3_home, q3_away, q4_home, q4_away "
        "FROM bball_results "
        "WHERE league = ? AND home_score IS NOT NULL "
        "ORDER BY date DESC LIMIT ?",
        (league, limit),
    )
    rows = cur.fetchall()
    if not rows:
        return {"n": 0, "avg_total": None, "avg_q4_total": None}
    totals = []
    q4s = []
    for (h, a, q1h, q1a, q2h, q2a, q3h, q3a, q4h, q4a) in rows:
        if h is None or a is None:
            continue
        totals.append(h + a)
        if (_quarters_valid(h, q1h, q2h, q3h, q4h)
                and _quarters_valid(a, q1a, q2a, q3a, q4a)
                and not _is_halves(q1h, q1a, q3h, q3a)):
            q4s.append(q4h + q4a)
    return {
        "n": len(rows),
        "avg_total": (sum(totals) / len(totals)) if totals else None,
        "avg_q4_total": (sum(q4s) / len(q4s)) if q4s else None,
    }


def find_result(conn, date_str, home_team, away_team, window=1):
    """The stored finished match for a fixture, or None.

    Settlement reads basketball scores straight from the local store (no
    results source covers hoops).  Names are matched normalized (case and
    punctuation insensitive) because the pick and the stored row both come from
    the day feed but may differ in spacing.  ``window`` widens the search to
    +/- that many days, since a late US tip-off can be stamped on the next
    calendar day.
    """
    h_norm = _normalize_name(home_team)
    a_norm = _normalize_name(away_team)
    try:
        base_day = datetime.strptime(str(date_str)[:10], "%Y-%m-%d").date()
    except (TypeError, ValueError):
        return None
    for offset in range(0, window + 1):
        for day in ({base_day, base_day + timedelta(days=offset),
                     base_day - timedelta(days=offset)}
                    if offset else {base_day}):
            for row in conn.execute(
                "SELECT home_team, away_team, home_score, away_score, "
                "q1_home, q1_away, q2_home, q2_away, q3_home, q3_away, "
                "q4_home, q4_away FROM bball_results WHERE date = ?",
                (day.isoformat(),),
            ):
                if (_normalize_name(row[0]) == h_norm
                        and _normalize_name(row[1]) == a_norm):
                    return {
                        "home_team": row[0], "away_team": row[1],
                        "home_score": row[2], "away_score": row[3],
                        "q1_home": row[4], "q1_away": row[5],
                        "q2_home": row[6], "q2_away": row[7],
                        "q3_home": row[8], "q3_away": row[9],
                        "q4_home": row[10], "q4_away": row[11],
                    }
    return None


def q4_total_if_valid(game):
    """Combined Q4 total of a stored game, or None when it is untrustworthy.

    Returns None when the game has no final score, or when its quarter scores
    are not real quarters (missing / wrong sum, or a two-halves record), so a
    Q4 market is never settled on a bogus number.
    """
    hs, as_ = game.get("home_score"), game.get("away_score")
    q1h, q1a = game.get("q1_home"), game.get("q1_away")
    q2h, q2a = game.get("q2_home"), game.get("q2_away")
    q3h, q3a = game.get("q3_home"), game.get("q3_away")
    q4h, q4a = game.get("q4_home"), game.get("q4_away")
    if not (_quarters_valid(hs, q1h, q2h, q3h, q4h)
            and _quarters_valid(as_, q1a, q2a, q3a, q4a)
            and not _is_halves(q1h, q1a, q3h, q3a)):
        return None
    return q4h + q4a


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
