#!/usr/bin/env python3
"""
WORLD-FOOTBALL DATA LAYER (Flashscore-backed)
=============================================
Supplies the football predictors with the two things they normally scrape from
Soccerbase, but for the worldwide leagues Soccerbase does not cover (Egypt,
Oman, Morocco, Saudi, ...):

  * fixtures for a day   -> fetch_fixtures(date_str)
  * a team's recent form -> team_results(team_id)

Both are shaped exactly like scraping.fetch_soccerbase_fixtures /
fetch_soccerbase_team_results, so the engines run unmodified -- the shared
functions in scraping.py dispatch here when SOCCER_SOURCE=flashscore.

Two free, key-less Flashscore feeds are used:

  1. Day feed  ``f_1_{day}_3_en_1``
     The whole day's card, every league.  Serves ~8 days back and a few days
     forward.  Records split by '~', fields by the '¬' separator, each field
     "CODE÷value":
       ZA league (on the league's header record; carried forward to its rows)
       AA match id            AD kickoff (unix ts)
       AE home team           AF away team
       JA home team id        JB away team id
       AG home goals          AH away goals
       AB status (3 = finished)

  2. Match feed  ``df_hh_1_{match_id}_3_en_1``
     Per fixture, the two teams' recent matches plus their head-to-head
     history -- deep history, available immediately.  This is what lets the
     world pass predict on day one: the day feed alone never holds more than
     ~8 days, i.e. about one game per team, which is far too thin for form.
     Field codes:
       KA  group   ("Overall", "<home> - Home", "<away> - Away")
       KB  section ("Last matches: <team>", "Head-to-head matches")
       KC  kickoff (unix ts)  KP  match id
       KF  league             KJ/KK home/away names ('*' marks the winner)
       KL  score "home:away"  KS  venue from the section team's view
       WIS w/d/l from the section team's view
       UQ/UO home/away team ids (match-feed id namespace)

Every fixture's form is persisted in SOCCER_RESULTS_DB, so the four engines
(run back-to-back by run_local.bat) pay for each match feed once.
"""

import logging
import re
import sqlite3
import time
from datetime import datetime, timezone

import requests

from config import (
    SOCCER_FEED_URL,
    SOCCER_H2H_URL,
    SOCCER_RESULTS_DB,
    SOCCER_MAX_DAYS_BACK,
    SOCCER_MAX_DAYS_FORWARD,
    SOCCER_H2H_MAX_PER_TEAM,
    SOCCER_H2H_DELAY,
    WORLD_SOCCER_EXCLUDED_KEYWORDS,
)

logger = logging.getLogger(__name__)

REQUEST_TIMEOUT = 20
FLASHSCORE_HEADERS = {
    "User-Agent": (
        "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
        "AppleWebKit/537.36 (KHTML, like Gecko) "
        "Chrome/136.0.0.0 Safari/537.36"
    ),
    "Referer": "https://www.flashscore.com/",
    "Origin": "https://www.flashscore.com",
    "x-fsign": "SW9D1eZo",
}

# Club-name noise stripped before cross-source comparison, so "Al Ahly SC"
# and "Al Ahly" collapse to the same key.
_NAME_NOISE = {
    "fc", "cf", "sc", "afc", "ac", "sk", "fk", "if", "bk", "cd", "ca",
    "club", "team", "cp", "cs", "as", "us", "sv", "kf", "nk",
}


def _norm_name(name):
    text = re.sub(r"[^a-z0-9 ]", " ", str(name or "").lower())
    return " ".join(p for p in text.split() if p and p not in _NAME_NOISE)


def _ts_to_date(value):
    """Unix-ts string -> 'YYYY-MM-DD' (UTC), or None."""
    try:
        return datetime.fromtimestamp(int(value), tz=timezone.utc).strftime("%Y-%m-%d")
    except (TypeError, ValueError, OSError):
        return None


def _parse_score(value):
    """'1:0' -> (1, 0), else None."""
    if not value or ":" not in value:
        return None
    home, _, away = value.partition(":")
    try:
        return int(home), int(away)
    except ValueError:
        return None


def _fields(block):
    out = {}
    for pair in block.split("\u00ac"):
        if "\u00f7" in pair:
            code, _, value = pair.partition("\u00f7")
            out[code] = value
    return out


# ---------------------------------------------------------------------------
# Day feed: fixtures
# ---------------------------------------------------------------------------
def _feed_offset(date_str):
    """Day offset for the day feed, or None when the feed cannot serve the date."""
    try:
        target = datetime.strptime(date_str, "%Y-%m-%d").date()
    except (ValueError, TypeError):
        return None
    offset = (target - datetime.now().date()).days
    if offset < -SOCCER_MAX_DAYS_BACK or offset > SOCCER_MAX_DAYS_FORWARD:
        return None
    return offset


def _parse_feed(text):
    """Yield match dicts from a raw day-feed body, carrying the league forward."""
    current_league = ""
    for block in text.split("~"):
        fields = _fields(block)
        if fields.get("ZA"):
            current_league = fields["ZA"]
        home = fields.get("AE")
        away = fields.get("AF")
        if not home or not away:
            continue
        yield {
            "match_id": fields.get("AA"),
            "league": current_league,
            "home": home,
            "away": away,
            "home_team_id": fields.get("JA"),
            "away_team_id": fields.get("JB"),
            "home_goals": fields.get("AG"),
            "away_goals": fields.get("AH"),
            "status": fields.get("AB"),
            "kickoff": fields.get("AD"),
        }


def _day_matches(date_str):
    """All matches (scheduled + finished) for date_str, or [] outside the window."""
    offset = _feed_offset(date_str)
    if offset is None:
        return []
    try:
        resp = requests.get(
            SOCCER_FEED_URL.format(day=offset),
            headers=FLASHSCORE_HEADERS,
            timeout=REQUEST_TIMEOUT,
        )
        resp.raise_for_status()
    except requests.RequestException as exc:
        logger.warning("[world-soccer] day feed failed for %s: %s", date_str, exc)
        return []
    return list(_parse_feed(resp.text))


def _league_ok(league):
    text = (league or "").lower()
    if not text:
        return False
    return not any(bad in text for bad in WORLD_SOCCER_EXCLUDED_KEYWORDS)


# ---------------------------------------------------------------------------
# Fixture de-duplication vs Soccerbase
# ---------------------------------------------------------------------------
_SB_KEY_CACHE = {}


def _soccerbase_fixture_keys(date_str):
    """Normalised (home, away) keys of the fixtures Soccerbase lists for a day.

    The world pass runs alongside the normal Soccerbase pass; dropping fixtures
    Soccerbase already carries keeps the same match from appearing twice on the
    board.  Best-effort: a Soccerbase fetch failure just means no de-dup.
    """
    if date_str in _SB_KEY_CACHE:
        return _SB_KEY_CACHE[date_str]
    keys = set()
    try:
        # The raw scraper, not the SOCCER_SOURCE dispatcher -- the dispatcher
        # would send us straight back here (infinite recursion).
        from scraping import _scrape_soccerbase_fixtures

        def _fetch(url):
            try:
                r = requests.get(url, headers=FLASHSCORE_HEADERS, timeout=REQUEST_TIMEOUT)
                return r.text if r.ok else None
            except requests.RequestException:
                return None

        for m in _scrape_soccerbase_fixtures(date_str, _fetch):
            keys.add((_norm_name(m.get("home")), _norm_name(m.get("away"))))
    except Exception as exc:  # pragma: no cover - network/parse best-effort
        logger.warning("[world-soccer] soccerbase de-dup skipped for %s: %s", date_str, exc)
    _SB_KEY_CACHE[date_str] = keys
    return keys


# ---------------------------------------------------------------------------
# Match feed: per-team form + head-to-head
# ---------------------------------------------------------------------------
def _fetch_h2h(match_id):
    """Raw match-feed records for a fixture, or None when the fetch failed."""
    url = SOCCER_H2H_URL.format(match_id=match_id)
    for attempt in range(3):
        try:
            resp = requests.get(url, headers=FLASHSCORE_HEADERS, timeout=REQUEST_TIMEOUT)
            resp.raise_for_status()
            return list(_parse_h2h(resp.text))
        except requests.RequestException as exc:
            if attempt == 2:
                logger.warning("[world-soccer] match feed failed for %s: %s", match_id, exc)
            else:
                time.sleep(0.5)
    return None


def _parse_h2h(text):
    """Yield the match feed's records, each tagged with its group and section."""
    group = ""
    section = ""
    for block in text.split("~"):
        fields = _fields(block)
        if "KA" in fields:
            group = fields["KA"]
            continue
        if "KB" in fields:
            section = fields["KB"]
            continue
        if "KL" in fields:
            fields["group"] = group
            fields["section"] = section
            yield fields


def _fixture_form_records(fixture, records):
    """Turn one fixture's match feed into (team_id, record) form rows.

    Only the "Overall" group is used: the "<team> - Home"/"<team> - Away"
    groups repeat the same matches already filtered by venue, and the engines
    filter on ``is_home`` themselves.
    """
    home_name = _norm_name(fixture["home"])
    away_name = _norm_name(fixture["away"])
    home_id = fixture["home_team_id"]
    away_id = fixture["away_team_id"]

    # The fixture's own row reveals both teams' ids in the match-feed namespace,
    # which is how head-to-head rows are attributed back to the fixture teams.
    home_feed_id = away_feed_id = None
    for r in records:
        if r.get("KP") == fixture["match_id"]:
            home_feed_id, away_feed_id = r.get("UQ"), r.get("UO")
            break

    out = []
    for r in records:
        if r.get("group") != "Overall":
            continue
        # Skip the fixture itself: the feed already carries a score for it, and
        # letting that into form would leak the result the engine is predicting.
        if r.get("KP") == fixture["match_id"]:
            continue
        score = _parse_score(r.get("KL"))
        if score is None:
            continue
        date_str = _ts_to_date(r.get("KC"))
        if not date_str:
            continue
        hg, ag = score
        section = r.get("section") or ""
        home_venue = (hg > ag) - (hg < ag)

        if section.startswith("Last matches:"):
            name = _norm_name(section.split(":", 1)[1])
            if name == home_name:
                team_id, is_home = home_id, r.get("KS") == "home"
            elif name == away_name:
                team_id, is_home = away_id, r.get("KS") == "home"
            else:
                continue
            gf, ga = (hg, ag) if is_home else (ag, hg)
            # The opponent is some third club in an unknown id namespace, so it
            # is left blank rather than guessed -- head-to-head rows below carry
            # the ids the engines match on.
            opponent_team_id = None
        elif section.startswith("Head-to-head"):
            # Attribute the same meeting to both fixture teams so either team's
            # results view can serve get_h2h_meetings.
            if home_feed_id is None or away_feed_id is None:
                continue
            teams = []
            if r.get("UQ") == home_feed_id and r.get("UO") == away_feed_id:
                teams = [(home_id, away_id, True), (away_id, home_id, False)]
            elif r.get("UQ") == away_feed_id and r.get("UO") == home_feed_id:
                teams = [(away_id, home_id, True), (home_id, away_id, False)]
            else:
                continue
            out.extend(
                _row(team_id, opp, is_home, score, date_str)
                for team_id, opp, is_home in teams
            )
            continue
        else:
            continue

        result = "W" if gf > ga else "L" if gf < ga else "D"
        out.append({
            "team_id": team_id,
            "date": date_str,
            "opponent_team_id": opponent_team_id,
            "is_home": bool(is_home),
            "gf": gf,
            "ga": ga,
            "result": result,
        })
    return out


def _row(team_id, opponent_id, is_home, score, date_str):
    hg, ag = score
    gf, ga = (hg, ag) if is_home else (ag, hg)
    return {
        "team_id": team_id,
        "date": date_str,
        "opponent_team_id": opponent_id,
        "is_home": bool(is_home),
        "gf": gf,
        "ga": ga,
        "result": "W" if gf > ga else "L" if gf < ga else "D",
    }


# ---------------------------------------------------------------------------
# Results store (fixtures' form + day-feed results, both forward-accumulated)
# ---------------------------------------------------------------------------
def open_results_db():
    conn = sqlite3.connect(SOCCER_RESULTS_DB)
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS soccer_results (
            match_id     TEXT PRIMARY KEY,
            date         TEXT,
            league       TEXT,
            home_team     TEXT,
            away_team     TEXT,
            home_team_id TEXT,
            away_team_id TEXT,
            home_goals   INTEGER,
            away_goals   INTEGER,
            kickoff      TEXT
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS soccer_team_form (
            team_id     TEXT,
            date        TEXT,
            opponent_team_id TEXT,
            is_home     INTEGER,
            gf          INTEGER,
            ga          INTEGER,
            result      TEXT,
            src_match_id TEXT,
            PRIMARY KEY (team_id, date, gf, ga, is_home, src_match_id)
        )
        """
    )
    conn.execute(
        """
        CREATE TABLE IF NOT EXISTS soccer_form_done (
            match_id TEXT PRIMARY KEY,
            date     TEXT
        )
        """
    )
    conn.execute("CREATE INDEX IF NOT EXISTS idx_sr_home ON soccer_results(home_team_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_sr_away ON soccer_results(away_team_id)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_sr_date ON soccer_results(date)")
    conn.execute("CREATE INDEX IF NOT EXISTS idx_stf_team ON soccer_team_form(team_id)")
    return conn


def collect_fixture_form(fixtures, date_str):
    """Fetch and store each fixture's per-team form, once per match.

    Returns the number of fixtures whose match feed was pulled.  Fixtures whose
    feed was already stored (by an earlier engine in the same run, or a
    previous day) are skipped, so the four engine runs share the cost.
    """
    pending = []
    conn = open_results_db()
    try:
        done = {
            row[0] for row in conn.execute("SELECT match_id FROM soccer_form_done")
        }
        pending = [f for f in fixtures if f["match_id"] and f["match_id"] not in done]
        if not pending:
            return 0

        fetched = 0
        for i, fixture in enumerate(pending):
            records = _fetch_h2h(fixture["match_id"])
            if i + 1 < len(pending):
                time.sleep(SOCCER_H2H_DELAY)
            if records is None:
                continue  # transient failure: leave unmarked so a later run retries
            rows = _fixture_form_records(fixture, records)
            _keep_recent(rows)
            conn.executemany(
                """
                INSERT OR IGNORE INTO soccer_team_form
                (team_id, date, opponent_team_id, is_home, gf, ga, result, src_match_id)
                VALUES (?,?,?,?,?,?,?,?)
                """,
                [
                    (r["team_id"], r["date"], r["opponent_team_id"], int(r["is_home"]),
                     r["gf"], r["ga"], r["result"], fixture["match_id"])
                    for r in rows
                ],
            )
            conn.execute(
                "INSERT OR IGNORE INTO soccer_form_done (match_id, date) VALUES (?,?)",
                (fixture["match_id"], date_str),
            )
            fetched += 1
        conn.commit()
        logger.info("[world-soccer] pulled %d match feed(s) for %s", fetched, date_str)
        return fetched
    finally:
        conn.close()


def _keep_recent(rows):
    """Trim to the most recent SOCCER_H2H_MAX_PER_TEAM rows per team, in place."""
    per_team = {}
    for r in sorted(rows, key=lambda x: x["date"], reverse=True):
        bucket = per_team.setdefault(r["team_id"], [])
        if len(bucket) < SOCCER_H2H_MAX_PER_TEAM:
            bucket.append(r)
    rows[:] = [r for bucket in per_team.values() for r in bucket]


def collect_results(days_back=SOCCER_MAX_DAYS_BACK):
    """Accumulate finished matches from the last `days_back` days into the store."""
    conn = open_results_db()
    today = datetime.now().date()
    inserted = 0
    for offset in range(0, -days_back - 1, -1):
        date_str = (today.fromordinal(today.toordinal() + offset)).strftime("%Y-%m-%d")
        for m in _day_matches(date_str):
            if m["status"] != "3":
                continue
            if not _league_ok(m["league"]):
                continue
            if m["home_goals"] in (None, "") or m["away_goals"] in (None, ""):
                continue
            if not m["match_id"]:
                continue
            cur = conn.execute(
                """
                INSERT OR IGNORE INTO soccer_results
                (match_id, date, league, home_team, away_team,
                 home_team_id, away_team_id, home_goals, away_goals, kickoff)
                VALUES (?,?,?,?,?,?,?,?,?,?)
                """,
                (
                    m["match_id"], date_str, m["league"], m["home"], m["away"],
                    m["home_team_id"], m["away_team_id"],
                    int(m["home_goals"]), int(m["away_goals"]), m["kickoff"],
                ),
            )
            inserted += cur.rowcount
    conn.commit()
    conn.close()
    logger.info("[world-soccer] collected %d new results", inserted)
    return inserted


# ---------------------------------------------------------------------------
# Engine-compatible providers
# ---------------------------------------------------------------------------
def fetch_fixtures(date_str):
    """Fixtures for date_str shaped like scraping.fetch_soccerbase_fixtures.

    Also pulls each fixture's per-team form (see collect_fixture_form), so the
    engines' follow-up team_results() calls are served from the local store.
    """
    sb_keys = _soccerbase_fixture_keys(date_str)
    seen = set()
    fixtures = []
    for m in _day_matches(date_str):
        if not _league_ok(m["league"]):
            continue
        if (_norm_name(m["home"]), _norm_name(m["away"])) in sb_keys:
            continue
        key = (m["home_team_id"], m["away_team_id"], m["league"])
        if key in seen:
            continue
        seen.add(key)
        fixtures.append({
            "match_id": m["match_id"],
            "league": m["league"],
            "home": m["home"],
            "away": m["away"],
            "home_team_id": m["home_team_id"],
            "away_team_id": m["away_team_id"],
            "date": date_str,
            "status": "Completed" if m["status"] == "3" else "Scheduled",
        })

    if fixtures:
        try:
            collect_fixture_form(fixtures, date_str)
        except Exception as exc:  # pragma: no cover - best-effort enrichment
            logger.warning("[world-soccer] form enrichment failed for %s: %s", date_str, exc)

    for f in fixtures:
        f.pop("match_id", None)
    return fixtures


def team_results(team_id):
    """A team's stored matches shaped like scraping.fetch_soccerbase_team_results.

    Returns dicts with gf/ga/total/is_home/result/date_str/opponent_team_id,
    newest first -- exactly what the shared form helpers expect.
    """
    if not team_id:
        return []
    conn = open_results_db()
    rows = []
    # Head-to-head rows first: they carry an opponent id, so when a fixture is
    # listed by both sources the de-dup below keeps the more informative row.
    for date_str, opp, is_home, gf, ga, result in conn.execute(
        """
        SELECT date, opponent_team_id, is_home, gf, ga, result
        FROM soccer_team_form WHERE team_id = ?
        ORDER BY date DESC
        """,
        (str(team_id),),
    ):
        rows.append((date_str, opp, is_home, gf, ga, result))
    for date_str, home_id, away_id, hg, ag in conn.execute(
        """
        SELECT date, home_team_id, away_team_id, home_goals, away_goals
        FROM soccer_results
        WHERE home_team_id = ? OR away_team_id = ?
        ORDER BY date DESC, kickoff DESC
        """,
        (str(team_id), str(team_id)),
    ):
        is_home = str(home_id) == str(team_id)
        gf = int(hg) if is_home else int(ag)
        ga = int(ag) if is_home else int(hg)
        rows.append((
            date_str,
            str(away_id) if is_home else str(home_id),
            int(is_home),
            gf,
            ga,
            "W" if gf > ga else "L" if gf < ga else "D",
        ))
    conn.close()

    merged = []
    seen = set()
    for date_str, opp, is_home, gf, ga, result in rows:
        key = (date_str, gf, ga, bool(is_home))
        if key in seen:
            continue
        seen.add(key)
        merged.append({
            "gf": gf,
            "ga": ga,
            "total": gf + ga,
            "is_home": bool(is_home),
            "result": result or ("W" if gf > ga else "L" if gf < ga else "D"),
            "date_str": date_str,
            "opponent_team_id": opp,
        })
    return merged


def main():
    import argparse

    parser = argparse.ArgumentParser(description="World-football Flashscore data layer")
    parser.add_argument("--collect", action="store_true",
                        help="Accumulate finished matches into soccer_results.db")
    parser.add_argument("--days", type=int, default=SOCCER_MAX_DAYS_BACK,
                        help="Days back to collect (default 8)")
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(asctime)s - %(levelname)s - %(message)s")
    if args.collect:
        n = collect_results(args.days)
        print(f"collected {n} new results")
    else:
        parser.print_help()


if __name__ == "__main__":
    main()
