#!/usr/bin/env python3
"""
PATTERN BACKTESTS -- Over / Under / BTTS / Home Win
===================================================

Replays every settled fixture held in SOCCER_RESULTS_DB against the pre-match
form blocks persisted alongside it, and measures the "streak pairing" signals
the engines do not model yet:

  * Over/Under -- one side scoring >=K goals in some recent games while the
                  OTHER side concedes >=K in some recent games (the user's
                  "team scores 4, opponent ships 3" idea), plus the shootout
                  variant where the same side both scores and concedes.
  * BTTS       -- both sides scoring AND conceding across a recent window.
  * Home Win   -- the most recent head-to-head, recovered from the two form
                  blocks (each block holds the same fixtures from its own
                  side), ending favourably / unfavourably for the fancied side.

It then replays the *existing* Elite-lane pattern gates (section 5) over the
same corpus, so a threshold can be judged on evidence rather than on a
hand-waved floor.

Data shape (see soccer_data.py): for every fixture the engines fetch a match
feed and store BOTH teams' last SOCCER_H2H_MAX_PER_TEAM matches, tagged with
src_match_id = the fixture being predicted.  So one row in soccer_form_done
gives us, for free: the home side's venue form, the away side's venue form,
their overall form, and any recent head-to-head between them.

Every form row used is strictly dated before the fixture, so there is no
outcome leakage.  Nothing here writes to the stores or to config.

Usage:
    python backtest_patterns.py                       # all sections
    python backtest_patterns.py --section over
    python backtest_patterns.py --min-n 25 --window 6
"""

import argparse
import sqlite3
from collections import defaultdict

from config import (
    SOCCER_RESULTS_DB,
    HW_CUP_COMPETITION_KEYWORDS,
    BTTS_CUP_COMPETITION_KEYWORDS,
    OVER_ELITE_WINDOW,
    OVER_ELITE_COMB_GF_MIN,
    OVER_ELITE_HOME_SCORED_MIN,
    OVER_ELITE_MIN_GAMES,
    UNDER_ELITE_HOME_WINDOW,
    UNDER_ELITE_HOME_UNDER25_MIN,
    UNDER_ELITE_AWAY_GF_MIN,
    UNDER_ELITE_AWAY_GA_MAX,
    BTTS_YES_ELITE_WINDOW,
    BTTS_YES_ELITE_BTTS_MIN,
    BTTS_YES_ELITE_GF_MIN,
    BTTS_NO_ELITE_AWAY_GF_MIN,
    BTTS_NO_ELITE_AWAY_SCORED_MIN,
    BTTS_NO_ELITE_HOME_U25_MIN,
    HW_ELITE_WINDOW,
    HW_ELITE_HOME_WIN_RATE,
    HW_ELITE_HOME_GA_MAX,
    HW_ELITE_AWAY_LOSS_RATE,
    HW_H2H_LAST_MEETING_VETO_ENABLED,
    BTTS_YES_REQUIRE_BOTH_SCORE_CONCEDE,
    BTTS_YES_BOTH_SCORE_CONCEDE_WINDOW,
    BTTS_YES_BOTH_SCORE_CONCEDE_MIN,
)

Z95 = 1.959964


# ---------------------------------------------------------------------------
# Corpus
# ---------------------------------------------------------------------------
def load_corpus():
    """Return (fixtures, blocks).

    fixtures -- settled matches: dict with teams, ids, goals, league, date.
    blocks   -- {(fixture_match_id, team_id): [(date, is_home, gf, ga), ...]}
                newest first.
    """
    conn = sqlite3.connect(SOCCER_RESULTS_DB)
    conn.row_factory = sqlite3.Row
    try:
        fixtures = [
            dict(r)
            for r in conn.execute(
                """
                SELECT match_id, date, league, home_team, away_team,
                       home_team_id, away_team_id, home_goals, away_goals
                FROM soccer_results
                WHERE home_goals IS NOT NULL AND away_goals IS NOT NULL
                """
            )
        ]
        raw = defaultdict(list)
        for r in conn.execute(
            """
            SELECT src_match_id, team_id, date, is_home, gf, ga
            FROM soccer_team_form
            WHERE gf IS NOT NULL AND ga IS NOT NULL
            """
        ):
            raw[(r["src_match_id"], str(r["team_id"]))].append(
                (r["date"], bool(r["is_home"]), int(r["gf"]), int(r["ga"]))
            )
    finally:
        conn.close()

    blocks = {}
    for key, rows in raw.items():
        rows.sort(key=lambda x: x[0], reverse=True)
        blocks[key] = rows
    return fixtures, blocks


def build_samples(fixtures, blocks, min_games=4):
    """Attach each fixture's pre-match form views; drop unusable fixtures.

    A fixture is usable when BOTH sides have >= min_games stored matches, so
    comparisons are not decided by one-game samples.
    """
    samples = []
    for f in fixtures:
        home = blocks.get((f["match_id"], str(f["home_team_id"])))
        away = blocks.get((f["match_id"], str(f["away_team_id"])))
        if not home or not away:
            continue
        cut = f["date"]
        home = [r for r in home if r[0] < cut]
        away = [r for r in away if r[0] < cut]
        if len(home) < min_games or len(away) < min_games:
            continue
        samples.append({
            "fixture": f,
            "date": f["date"],
            "home_all": home,
            "away_all": away,
            "home_venue": [r for r in home if r[1]],
            "away_venue": [r for r in away if not r[1]],
            "h2h": derive_h2h(home, away),
        })
    return samples


def derive_h2h(home_rows, away_rows):
    """Recent meetings between the two sides, recovered from the mirror pairs.

    The same fixture is stored twice -- once in each team's block -- with the
    score flipped and the venue inverted, so a mirror match identifies a real
    head-to-head.  Returns newest first, as (date, home_gf, home_ga).
    """
    away_by_date = defaultdict(list)
    for date, is_home, gf, ga in away_rows:
        away_by_date[date].append((is_home, gf, ga))

    seen = set()
    meetings = []
    for date, is_home, gf, ga in home_rows:
        for a_home, a_gf, a_ga in away_by_date.get(date, []):
            if gf == a_ga and ga == a_gf and is_home != a_home:
                key = (date, gf, ga)
                if key not in seen:
                    seen.add(key)
                    meetings.append((date, gf, ga))
    meetings.sort(key=lambda x: x[0], reverse=True)
    return meetings


# ---------------------------------------------------------------------------
# Small stats helpers
# ---------------------------------------------------------------------------
class Tally:
    """Hits over trials, with a 95% normal margin of error."""

    def __init__(self):
        self.n = 0
        self.hits = 0

    def add(self, hit):
        self.n += 1
        self.hits += int(bool(hit))

    @property
    def pct(self):
        return 100.0 * self.hits / self.n if self.n else 0.0

    @property
    def margin(self):
        if not self.n:
            return 0.0
        p = self.hits / self.n
        return 100.0 * Z95 * ((p * (1 - p) / self.n) ** 0.5) if 0 < p < 1 else 0.0

    def __str__(self):
        return "%5.1f%% +/-%4.1f n=%4d" % (self.pct, self.margin, self.n)


def is_cup(league, keywords):
    low = (league or "").lower()
    return any(k in low for k in keywords)


def count(rows, pred, window):
    """How many of the newest `window` rows satisfy pred(gf, ga)."""
    return sum(1 for _, _, gf, ga in rows[:window] if pred(gf, ga))


def scored(rows, window):
    return count(rows, lambda gf, ga: gf >= 1, window)


def goals_for(rows, window):
    return sum(gf for _, _, gf, _ in rows[:window])


def goals_against(rows, window):
    return sum(ga for _, _, _, ga in rows[:window])


def over(s, line):
    f = s["fixture"]
    return f["home_goals"] + f["away_goals"] > line


def btts_yes(s):
    f = s["fixture"]
    return f["home_goals"] >= 1 and f["away_goals"] >= 1


def home_win(s):
    f = s["fixture"]
    return f["home_goals"] > f["away_goals"]


def home_not_lose(s):
    f = s["fixture"]
    return f["home_goals"] >= f["away_goals"]


def header(title):
    print("\n" + "=" * 84)
    print(title)
    print("=" * 84)


def triple_line(label, t25, t35, t45, b25=None, b35=None, b45=None):
    lift = ""
    if b25 is not None and b25.n:
        lift = "  O2.5 lift %+5.1f | O3.5 lift %+5.1f" % (t25.pct - b25.pct, t35.pct - b35.pct)
    print("  %-56s %s %s %s%s"
          % (label, t25, t35, t45, lift))


# ---------------------------------------------------------------------------
# Section 1: corpus
# ---------------------------------------------------------------------------
def section_corpus(samples):
    header("1. CORPUS")
    print("  usable fixtures (both form blocks, >=4 games per side): %d" % len(samples))
    h2h = [s for s in samples if s["h2h"]]
    print("  of those, prior head-to-head recoverable from the blocks: %d (%.1f%%)"
          % (len(h2h), 100.0 * len(h2h) / max(1, len(samples))))
    dates = sorted(s["date"] for s in samples)
    if dates:
        print("  window: %s .. %s" % (dates[0], dates[-1]))

    t = {k: Tally() for k in ("o25", "o35", "o45", "u25", "btts", "nobtts", "hw", "hnl")}
    for s in samples:
        t["o25"].add(over(s, 2.5))
        t["o35"].add(over(s, 3.5))
        t["o45"].add(over(s, 4.5))
        t["u25"].add(not over(s, 2.5))
        t["btts"].add(btts_yes(s))
        t["nobtts"].add(not btts_yes(s))
        t["hw"].add(home_win(s))
        t["hnl"].add(home_not_lose(s))
    print("\n  BASELINES (every usable fixture)")
    for name in ("o25", "o35", "o45", "u25", "btts", "nobtts", "hw", "hnl"):
        print("    %-8s %s" % (name.upper(), t[name]))
    return t


# ---------------------------------------------------------------------------
# Section 2: Over / Under -- attack streak paired with the opposite leak
# ---------------------------------------------------------------------------
def _signal_sets(s, window, attack_line, leak_line, hits, scope):
    """The four primitive streak signals for one fixture."""
    if scope == "venue":
        h_rows, a_rows = s["home_venue"], s["away_venue"]
    else:
        h_rows, a_rows = s["home_all"], s["away_all"]
    h_att = count(h_rows, lambda gf, ga: gf >= attack_line, window) >= hits
    h_leak = count(h_rows, lambda gf, ga: ga >= leak_line, window) >= hits
    a_att = count(a_rows, lambda gf, ga: gf >= attack_line, window) >= hits
    a_leak = count(a_rows, lambda gf, ga: ga >= leak_line, window) >= hits
    return h_att, h_leak, a_att, a_leak


def _over_gates(samples, min_n, window):
    """Evaluate every gate shape over the threshold grid."""
    results = []
    for scope in ("venue", "overall"):
        for w in sorted({3, 4, window}):
            for attack_line in (2, 3, 4):
                for leak_line in (2, 3, 4):
                    for hits in range(1, w + 1):
                        buckets = {name: (Tally(), Tally(), Tally()) for name in
                                   ("pair", "cross", "shootout")}
                        for s in samples:
                            h_att, h_leak, a_att, a_leak = _signal_sets(
                                s, w, attack_line, leak_line, hits, scope)
                            shapes = (
                                ("pair", h_att and a_leak),
                                ("cross", h_att and a_leak and a_att),
                                ("shootout", h_att and a_leak and a_att and h_leak),
                            )
                            for name, ok in shapes:
                                if ok:
                                    t25, t35, t45 = buckets[name]
                                    t25.add(over(s, 2.5))
                                    t35.add(over(s, 3.5))
                                    t45.add(over(s, 4.5))
                        for name, (t25, t35, t45) in buckets.items():
                            if t25.n < min_n:
                                continue
                            if name == "pair":
                                lbl = ("%s: host scores >=%d x%d/%d + visitor ships >=%d x%d/%d"
                                       % (scope, attack_line, hits, w, leak_line, hits, w))
                            elif name == "cross":
                                lbl = ("%s: host>=%d x%d/%d + visitor ships>=%d + visitor scores>=%d"
                                       % (scope, attack_line, hits, w, leak_line, attack_line))
                            else:
                                lbl = ("%s: BOTH sides score>=%d and ship>=%d, x%d/%d"
                                       % (scope, attack_line, leak_line, hits, w))
                            results.append((t25, t35, t45, lbl))
    return results


def section_over(samples, min_n, window):
    header("2. OVER / UNDER -- attack streak paired with the opposite leak")
    base = {ln: Tally() for ln in (2.5, 3.5, 4.5)}
    for s in samples:
        for ln in base:
            base[ln].add(over(s, ln))
    print("  baseline: O2.5 %s | O3.5 %s | O4.5 %s"
          % (base[2.5], base[3.5], base[4.5]))
    print("  venue = home side's home games / away side's away games;"
          " overall = all recent games\n")

    results = _over_gates(samples, min_n, window)

    def show(title, rows):
        print("\n  " + title)
        for t25, t35, t45, lbl in rows:
            triple_line(lbl, t25, t35, t45, base[2.5], base[3.5], base[4.5])

    show("BEST FOR OVER 2.5 (ranked by hit rate)",
         sorted(results, key=lambda r: -r[0].pct)[:14])
    show("BEST FOR OVER 3.5 (ranked by hit rate)",
         sorted(results, key=lambda r: -r[1].pct)[:14])
    show("HIGHEST VOLUME, OVER 2.5 >= baseline + 8pt",
         sorted([r for r in results if r[0].pct - base[2.5].pct >= 8.0],
                key=lambda r: -r[0].n)[:10])
    show("MOST OVER-2.5-HOSTILE (candidate Over vetoes / Under signals)",
         sorted(results, key=lambda r: r[0].pct)[:10])
    return results


# ---------------------------------------------------------------------------
# Section 3: BTTS -- both sides scoring and conceding
# ---------------------------------------------------------------------------
def section_btts(samples, min_n, window):
    header("3. BTTS -- both sides scoring AND conceding in the same window")
    samples = [s for s in samples
               if not is_cup(s["fixture"]["league"], BTTS_CUP_COMPETITION_KEYWORDS)]
    print("  cups excluded (BTTS_DROP_CUP_COMPETITIONS is on in production)")
    base = Tally()
    base_no = Tally()
    for s in samples:
        base.add(btts_yes(s))
        base_no.add(not btts_yes(s))
    print("  baseline BTTS Yes %s | BTTS No %s\n" % (base, base_no))

    rows = []
    for w in sorted({4, 5, window}):
        for scored_min in range(2, w + 1):
            for conceded_min in range(1, w + 1):
                t = Tally()
                for s in samples:
                    h_rows, a_rows = s["home_all"], s["away_all"]
                    if scored(h_rows, w) < scored_min or scored(a_rows, w) < scored_min:
                        continue
                    if (count(h_rows, lambda gf, ga: ga >= 1, w) < conceded_min
                            or count(a_rows, lambda gf, ga: ga >= 1, w) < conceded_min):
                        continue
                    t.add(btts_yes(s))
                if t.n >= min_n:
                    rows.append((t.pct, t, "both scored >=%d/%d AND both conceded >=%d/%d"
                                 % (scored_min, w, conceded_min, w)))
    rows.sort(key=lambda r: -r[0])
    print("  BTTS YES GATES (n >= %d)" % min_n)
    for _, t, lbl in rows[:12]:
        print("  %-56s %s   lift %+5.1f" % (lbl, t, t.pct - base.pct))
    print("\n  BTTS YES -- HIGHEST VOLUME among those beating baseline by >=5pt")
    for _, t, lbl in sorted([r for r in rows if r[0] - base.pct >= 5.0],
                            key=lambda r: -r[1].n)[:8]:
        print("  %-56s %s   lift %+5.1f" % (lbl, t, t.pct - base.pct))

    print("\n  BTTS NO GATES -- clean-sheet streaks")
    rows = []
    for w in sorted({4, 5, window}):
        for cs_min in range(1, w + 1):
            t = Tally()
            for s in samples:
                h_rows, a_rows = s["home_all"], s["away_all"]
                if (count(h_rows, lambda gf, ga: ga == 0, w) < cs_min
                        or count(a_rows, lambda gf, ga: gf == 0, w) < cs_min):
                    continue
                t.add(not btts_yes(s))
            if t.n >= min_n:
                rows.append((t.pct, t, "host shipped 0 in >=%d/%d AND visitor blanked in >=%d/%d"
                             % (cs_min, w, cs_min, w)))
    rows.sort(key=lambda r: -r[0])
    for _, t, lbl in rows[:8]:
        print("  %-56s %s   lift %+5.1f" % (lbl, t, t.pct - base_no.pct))


# ---------------------------------------------------------------------------
# Section 4: Home Win -- last head-to-head meeting
# ---------------------------------------------------------------------------
def _fancied_host(s, wins_needed=3, window=5):
    rows = s["home_venue"][:window]
    if len(rows) < window:
        return False
    return sum(1 for _, _, gf, ga in rows if gf > ga) >= wins_needed


def section_h2h(samples):
    header("4. HOME WIN -- the last head-to-head meeting")
    cup_kw = HW_CUP_COMPETITION_KEYWORDS
    pool = [s for s in samples if s["h2h"] and not is_cup(s["fixture"]["league"], cup_kw)]
    print("  fixtures with a recoverable prior meeting (cups excluded): %d" % len(pool))

    base = Tally()
    base_fav = Tally()
    for s in pool:
        base.add(home_win(s))
        if _fancied_host(s):
            base_fav.add(home_win(s))
    print("  baseline Home Win %s | fancied hosts only %s\n" % (base, base_fav))

    def report(title, key, pool_rows, baseline):
        print("  " + title)
        groups = defaultdict(Tally)
        for s in pool_rows:
            groups[key(s)].add(home_win(s))
        for label in sorted(groups):
            t = groups[label]
            if t.n >= 0:
                print("    %-46s %s   lift %+5.1f" % (label, t, t.pct - baseline.pct))

    def last_outcome(s):
        _, gf, ga = s["h2h"][0]
        return "last meeting: host win" if gf > ga else (
            "last meeting: draw" if gf == ga else "last meeting: visitor win")

    report("BY OUTCOME OF THE LAST MEETING (%d fixtures)" % len(pool), last_outcome, pool, base)
    report("SAME, RESTRICTED TO FANCIED HOSTS (won >=3 of last 5 at home)",
           last_outcome, [s for s in pool if _fancied_host(s)], base_fav)

    print("\n  HOST'S GOALS IN THE LAST MEETING (full pool)")
    for label, pred in (
        ("host scored 0 (blanked)", lambda gf, ga: gf == 0),
        ("host scored exactly 1", lambda gf, ga: gf == 1),
        ("host scored >=2", lambda gf, ga: gf >= 2),
        ("host scored >=3", lambda gf, ga: gf >= 3),
        ("host won by >=2", lambda gf, ga: gf - ga >= 2),
    ):
        t = Tally()
        for s in pool:
            if pred(s["h2h"][0][1], s["h2h"][0][2]):
                t.add(home_win(s))
        print("    %-46s %s   lift %+5.1f" % (label, t, t.pct - base.pct))

    print("\n  SAME, RESTRICTED TO FANCIED HOSTS (controls for host strength)")
    for label, pred in (
        ("host blanked last meeting", lambda gf, ga: gf == 0),
        ("host won last meeting", lambda gf, ga: gf > ga),
        ("host won last meeting by >=2", lambda gf, ga: gf - ga >= 2),
        ("host lost last meeting", lambda gf, ga: gf < ga),
    ):
        t = Tally()
        for s in pool:
            if _fancied_host(s) and pred(s["h2h"][0][1], s["h2h"][0][2]):
                t.add(home_win(s))
        print("    %-46s %s   lift %+5.1f" % (label, t, t.pct - base_fav.pct))

    print("\n  HOME-NOT-LOSE view (safer market)")
    t = Tally()
    for s in pool:
        if s["h2h"][0][1] < s["h2h"][0][2]:
            t.add(home_not_lose(s))
    print("    after losing the last meeting  %s" % t)
    t2 = Tally()
    for s in pool:
        if s["h2h"][0][1] == 0:
            t2.add(home_not_lose(s))
    print("    after a blank last meeting     %s" % t2)
    print("    pool baseline not-lose        %s"
          % _tally([home_not_lose(s) for s in pool]))

    print("\n  VETO SIMULATION on the fancied-host pool (what the lane would keep)")
    fav = [s for s in pool if _fancied_host(s)]
    vetoes = [
        ("no veto", lambda s: False),
        ("drop host blanked last meeting", lambda s: s["h2h"][0][1] == 0),
        ("drop last meeting lost", lambda s: s["h2h"][0][1] < s["h2h"][0][2]),
        ("drop blanked OR lost", lambda s: s["h2h"][0][1] == 0 or s["h2h"][0][1] < s["h2h"][0][2]),
        ("drop unless host scored >=2 last meeting", lambda s: s["h2h"][0][1] < 2),
    ]
    start = len(fav)
    for label, veto in vetoes:
        t = Tally()
        for s in fav:
            if veto(s):
                continue
            t.add(home_win(s))
        print("    %-42s %s   kept %d/%d" % (label, t, t.n, start))


def _tally(flags):
    t = Tally()
    for f in flags:
        t.add(f)
    return t


# ---------------------------------------------------------------------------
# Section 5: audit the existing Elite pattern gates
# ---------------------------------------------------------------------------
def section_elite_audit(samples):
    header("5. EXISTING ELITE PATTERN GATES REPLAYED (no probability model)")
    print("  These are the pattern conditions only -- the engines additionally")
    print("  require ELITE_MIN_PROB.  A pattern that cannot clear ~90% on its")
    print("  own cannot be carried by the floor.\n")

    # Over 2.5 Elite
    t, n_pool = Tally(), 0
    for s in samples:
        h, a = s["home_all"], s["away_all"]
        if len(h) < OVER_ELITE_MIN_GAMES or len(a) < OVER_ELITE_MIN_GAMES:
            continue
        n_pool += 1
        gf_h = goals_for(h, OVER_ELITE_WINDOW) / min(len(h), OVER_ELITE_WINDOW)
        gf_a = goals_for(a, OVER_ELITE_WINDOW) / min(len(a), OVER_ELITE_WINDOW)
        if gf_h + gf_a < OVER_ELITE_COMB_GF_MIN:
            continue
        if scored(h, OVER_ELITE_WINDOW) < OVER_ELITE_HOME_SCORED_MIN * min(len(h), OVER_ELITE_WINDOW):
            continue
        if not h or h[0][2] != 0:          # host blanked in its last game
            continue
        t.add(over(s, 2.5))
    print("  OVER 2.5 ELITE  comb GF>=%.1f, host scored>=%.0f%%, host blanked last game"
          % (OVER_ELITE_COMB_GF_MIN, 100 * OVER_ELITE_HOME_SCORED_MIN))
    print("    Over 2.5 hit %s   (pool with >=%d games both sides: %d)"
          % (t, OVER_ELITE_MIN_GAMES, n_pool))

    # Under 2.5 Elite
    t, n_pool = Tally(), 0
    for s in samples:
        h, a = s["home_all"], s["away_all"]
        if len(h) < 8 or len(a) < 8:
            continue
        n_pool += 1
        w = UNDER_ELITE_HOME_WINDOW
        if count(h, lambda gf, ga: gf + ga <= 2, w) < UNDER_ELITE_HOME_UNDER25_MIN:
            continue
        gf_a = goals_for(a, w) / min(len(a), w)
        ga_a = goals_against(a, w) / min(len(a), w)
        if gf_a < UNDER_ELITE_AWAY_GF_MIN or ga_a > UNDER_ELITE_AWAY_GA_MAX:
            continue
        t.add(not over(s, 2.5))
    print("  UNDER 2.5 ELITE host U2.5>=%d/%d, visitor %.1f+ GF and <=%.1f GA"
          % (UNDER_ELITE_HOME_UNDER25_MIN, UNDER_ELITE_HOME_WINDOW,
             UNDER_ELITE_AWAY_GF_MIN, UNDER_ELITE_AWAY_GA_MAX))
    print("    Under 2.5 hit %s   (pool with >=8 games both sides: %d)" % (t, n_pool))

    # BTTS Yes Elite
    t, n_pool = Tally(), 0
    for s in samples:
        h, a = s["home_all"], s["away_all"]
        w = BTTS_YES_ELITE_WINDOW
        if len(h) < 8 or len(a) < 8:
            continue
        n_pool += 1
        b_h = count(h, lambda gf, ga: gf >= 1 and ga >= 1, w) / min(len(h), w)
        b_a = count(a, lambda gf, ga: gf >= 1 and ga >= 1, w) / min(len(a), w)
        if b_h < BTTS_YES_ELITE_BTTS_MIN or b_a < BTTS_YES_ELITE_BTTS_MIN:
            continue
        if (goals_for(h, w) / min(len(h), w) < BTTS_YES_ELITE_GF_MIN
                or goals_for(a, w) / min(len(a), w) < BTTS_YES_ELITE_GF_MIN):
            continue
        t.add(btts_yes(s))
    print("  BTTS YES ELITE  both BTTS-rate>=%.0f%%, both >=%.1f GF/game over %d"
          % (100 * BTTS_YES_ELITE_BTTS_MIN, BTTS_YES_ELITE_GF_MIN, BTTS_YES_ELITE_WINDOW))
    print("    BTTS Yes hit %s   (pool: %d)" % (t, n_pool))

    # BTTS No Elite
    t = Tally()
    for s in samples:
        h, a = s["home_all"], s["away_all"]
        w = BTTS_YES_ELITE_WINDOW
        if len(h) < 8 or len(a) < 8:
            continue
        if (goals_for(a, w) / min(len(a), w) < BTTS_NO_ELITE_AWAY_GF_MIN
                or scored(a, w) / min(len(a), w) < BTTS_NO_ELITE_AWAY_SCORED_MIN):
            continue
        if count(h, lambda gf, ga: gf + ga < 2.5, w) / min(len(h), w) < BTTS_NO_ELITE_HOME_U25_MIN:
            continue
        t.add(not btts_yes(s))
    print("  BTTS NO ELITE   visitor >=%.1f GF & scores in >=%.0f%%, host U2.5>=%.0f%%"
          % (BTTS_NO_ELITE_AWAY_GF_MIN, 100 * BTTS_NO_ELITE_AWAY_SCORED_MIN,
             100 * BTTS_NO_ELITE_HOME_U25_MIN))
    print("    BTTS No hit %s" % t)

    # Home Win Elite
    t = Tally()
    for s in samples:
        hv, av = s["home_venue"], s["away_venue"]
        w = HW_ELITE_WINDOW
        if len(hv) < w or len(av) < w - 1:
            continue
        wins = sum(1 for _, _, gf, ga in hv[:w] if gf > ga)
        if wins / w < HW_ELITE_HOME_WIN_RATE:
            continue
        if goals_against(hv, w) > HW_ELITE_HOME_GA_MAX:
            continue
        losses = sum(1 for _, _, gf, ga in av[:w - 1] if gf < ga)
        if losses / (w - 1) < HW_ELITE_AWAY_LOSS_RATE:
            continue
        t.add(home_win(s))
    print("  HOME WIN ELITE  host won >=%.0f%% of last %d at home, GA<=%d,"
          " visitor lost >=%.0f%% of last %d away"
          % (100 * HW_ELITE_HOME_WIN_RATE, HW_ELITE_WINDOW, HW_ELITE_HOME_GA_MAX,
             100 * HW_ELITE_AWAY_LOSS_RATE, HW_ELITE_WINDOW - 1))
    print("    Home Win hit %s" % t)


# ---------------------------------------------------------------------------
# Section 6: chronological split of the headline gates
# ---------------------------------------------------------------------------
def section_split(samples, split_date):
    header("6. CHRONOLOGICAL SPLIT (train < %s <= holdout)" % split_date)
    gates = [
        ("OVER2.5 host>=4 x1/4 + visitor ships>=2 x1/4",
         lambda s: (count(s["home_venue"], lambda gf, ga: gf >= 4, 4) >= 1
                    and count(s["away_venue"], lambda gf, ga: ga >= 2, 4) >= 1),
         lambda s: over(s, 2.5)),
        ("OVER3.5 host>=3 x2/4 + visitor ships>=3 x2/4",
         lambda s: (count(s["home_venue"], lambda gf, ga: gf >= 3, 4) >= 2
                    and count(s["away_venue"], lambda gf, ga: ga >= 3, 4) >= 2),
         lambda s: over(s, 3.5)),
        ("OVER3.5 gate + 3+ x2/6 & ships 3+ x2/6",
         lambda s: _o35_gate_proxy(s) and _att_leak_pair(s, "overall", 6, 2, 2),
         lambda s: over(s, 3.5)),
        ("OVER3.5 gate WITHOUT the streak (control)",
         lambda s: _o35_gate_proxy(s) and not _att_leak_pair(s, "overall", 6, 2, 2),
         lambda s: over(s, 3.5)),
        ("BTTS both scored>=4/5 and conceded>=3/5",
         lambda s: (scored(s["home_all"], 5) >= 4 and scored(s["away_all"], 5) >= 4
                    and count(s["home_all"], lambda gf, ga: ga >= 1, 5) >= 3
                    and count(s["away_all"], lambda gf, ga: ga >= 1, 5) >= 3),
         btts_yes),
        ("BTTS gate + signal (both scored>=4/5 and conceded>=4/5)",
         lambda s: _btts_gate_proxy(s) and _new_btts_signal(s, "vol"),
         btts_yes),
        ("BTTS gate WITHOUT that signal (control)",
         lambda s: _btts_gate_proxy(s) and not _new_btts_signal(s, "vol"),
         btts_yes),
        ("BTTS gate + strict signal (both scored>=3/4 and conceded>=4/4)",
         lambda s: _btts_gate_proxy(s) and _new_btts_signal(s, "strict"),
         btts_yes),
        ("HW host won the last meeting by >=2",
         lambda s: bool(s["h2h"]) and s["h2h"][0][1] - s["h2h"][0][2] >= 2,
         home_win),
        ("HW host blanked the last meeting (veto)",
         lambda s: bool(s["h2h"]) and s["h2h"][0][1] == 0,
         home_win),
        ("HW lost the last meeting (veto)",
         lambda s: bool(s["h2h"]) and s["h2h"][0][1] < s["h2h"][0][2],
         home_win),
    ]
    for label, gate, outcome in gates:
        train, hold = Tally(), Tally()
        for s in samples:
            if not gate(s):
                continue
            (train if s["date"] < split_date else hold).add(outcome(s))
        print("  %s\n    train  %s\n    holdout%s" % (label, train, hold))


# ---------------------------------------------------------------------------
# Section 7: incremental value on top of the production gates
# ---------------------------------------------------------------------------
def _over_gate_proxy(s):
    """Mirror of the Over 2.5 perfect-form gate for sides with 6 venue games.

    Reproduces the always-on checks in apply_over_algorithm: both sides Over
    2.5 in >=4/6 venue games, >=18 total goals over those 6, last match >=2
    total, and both sides scored / went over in >=2 of their last 3 venue
    games.  The thin-data branches and the confidence model are not modelled.
    """
    h6, a6 = s["home_venue"][:6], s["away_venue"][:6]
    if len(h6) < 6 or len(a6) < 6:
        return False
    for rows in (h6, a6):
        if sum(1 for _, _, gf, ga in rows if gf + ga > 2.5) < 4:
            return False
        if goals_for(rows, 6) + goals_against(rows, 6) < 18:
            return False
        if rows[0][2] + rows[0][3] < 2:
            return False
        if scored(rows[:3], 3) < 2:
            return False
        if sum(1 for _, _, gf, ga in rows[:3] if gf + ga > 2.5) < 2:
            return False
    return True


def _btts_gate_proxy(s):
    """Mirror of the BTTS gate: either side BTTS in >=3 of its last 6 venue games."""
    h6, a6 = s["home_venue"][:6], s["away_venue"][:6]
    if len(h6) < 6 or len(a6) < 6:
        return False
    h_btts = sum(1 for _, _, gf, ga in h6 if gf >= 1 and ga >= 1)
    a_btts = sum(1 for _, _, gf, ga in a6 if gf >= 1 and ga >= 1)
    return h_btts >= 3 or a_btts >= 3


def _new_over_signal(s, kind):
    h, a = s["home_all"], s["away_all"]
    if kind == "A":     # one side scored 4+, the other shipped 2+, last 4 games
        return (count(h, lambda gf, ga: gf >= 4, 4) >= 1
                and count(a, lambda gf, ga: ga >= 2, 4) >= 1)
    if kind == "A6":    # same, last 6 games (more volume)
        return (count(h, lambda gf, ga: gf >= 4, 6) >= 1
                and count(a, lambda gf, ga: ga >= 2, 6) >= 1)
    if kind == "B":     # shootout: BOTH sides scored 3+ and shipped 2+ in last 4
        return (count(h, lambda gf, ga: gf >= 3, 4) >= 1
                and count(a, lambda gf, ga: gf >= 3, 4) >= 1
                and count(h, lambda gf, ga: ga >= 2, 4) >= 1
                and count(a, lambda gf, ga: ga >= 2, 4) >= 1)
    raise ValueError(kind)


def _new_btts_signal(s, kind):
    h, a = s["home_all"], s["away_all"]
    if kind == "vol":   # both scored >=4/5 and both conceded >=4/5
        return (scored(h, 5) >= 4 and scored(a, 5) >= 4
                and count(h, lambda gf, ga: ga >= 1, 5) >= 4
                and count(a, lambda gf, ga: ga >= 1, 5) >= 4)
    if kind == "strict":  # both scored >=3/4 and both conceded >=4/4
        return (scored(h, 4) >= 3 and scored(a, 4) >= 3
                and count(h, lambda gf, ga: ga >= 1, 4) >= 4
                and count(a, lambda gf, ga: ga >= 1, 4) >= 4)
    raise ValueError(kind)


def _o35_gate_proxy(s):
    """Mirror of the Over 3.5 gate: BOTH sides' last 6 games went Over 1.5."""
    for rows in (s["home_all"], s["away_all"]):
        if len(rows) < 6:
            return False
        if sum(1 for _, _, gf, ga in rows[:6] if gf + ga >= 2) < 6:
            return False
    return True


def _btts_yes_elite(s):
    """The BTTS Yes Elite pattern gate (config-driven)."""
    h, a = s["home_all"], s["away_all"]
    w = BTTS_YES_ELITE_WINDOW
    if len(h) < 8 or len(a) < 8:
        return False
    b_h = count(h, lambda gf, ga: gf >= 1 and ga >= 1, w) / min(len(h), w)
    b_a = count(a, lambda gf, ga: gf >= 1 and ga >= 1, w) / min(len(a), w)
    if b_h < BTTS_YES_ELITE_BTTS_MIN or b_a < BTTS_YES_ELITE_BTTS_MIN:
        return False
    return (goals_for(h, w) / min(len(h), w) >= BTTS_YES_ELITE_GF_MIN
            and goals_for(a, w) / min(len(a), w) >= BTTS_YES_ELITE_GF_MIN)


def section_incremental(samples):
    header("7. INCREMENTAL VALUE -- new signal ON TOP of the production gate")
    print("  Left column: the fixture already clears the current gate.\n")

    pool = [s for s in samples if _over_gate_proxy(s)]
    base = _tally([over(s, 2.5) for s in pool])
    print("  OVER 2.5 -- current gate proxy: %s" % base)
    for kind, label in (("A", "host scored >=4 x1/4 AND visitor shipped >=2 x1/4"),
                        ("A6", "host scored >=4 x1/6 AND visitor shipped >=2 x1/6"),
                        ("B", "BOTH scored >=3 and shipped >=2, x1/4")):
        inside = _tally([over(s, 2.5) for s in pool if _new_over_signal(s, kind)])
        outside = _tally([over(s, 2.5) for s in pool if not _new_over_signal(s, kind)])
        print("    + %s\n        with  %s\n        without %s" % (label, inside, outside))

    pool = [s for s in samples if _o35_gate_proxy(s)]
    base = _tally([over(s, 3.5) for s in pool])
    print("\n  OVER 3.5 -- current gate proxy (both sides 6/6 Over 1.5): %s" % base)
    for kind in ("A", "A6", "B"):
        inside = _tally([over(s, 3.5) for s in pool if _new_over_signal(s, kind)])
        outside = _tally([over(s, 3.5) for s in pool if not _new_over_signal(s, kind)])
        print("    %-6s with %s | without %s" % (kind, inside, outside))

    pool = [s for s in samples
            if _btts_gate_proxy(s)
            and not is_cup(s["fixture"]["league"], BTTS_CUP_COMPETITION_KEYWORDS)]
    base = _tally([btts_yes(s) for s in pool])
    print("\n  BTTS YES -- current gate proxy (either side BTTS in >=3/6 venue): %s" % base)
    for kind, label in (("vol", "BOTH scored >=4/5 AND both conceded >=4/5"),
                        ("strict", "BOTH scored >=3/4 AND both conceded >=4/4")):
        inside = _tally([btts_yes(s) for s in pool if _new_btts_signal(s, kind)])
        outside = _tally([btts_yes(s) for s in pool if not _new_btts_signal(s, kind)])
        print("    + %s\n        with  %s\n        without %s" % (label, inside, outside))

    elite = [s for s in samples if _btts_yes_elite(s)]
    print("\n  BTTS YES ELITE pattern alone: %s" % _tally([btts_yes(s) for s in elite]))
    for kind in ("vol", "strict"):
        t = _tally([btts_yes(s) for s in elite if _new_btts_signal(s, kind)])
        print("    + %-6s %s" % (kind, t))


# ---------------------------------------------------------------------------
# Section 8: the 3+-in->=2/6 streak variant (one side attacks, other ships)
# ---------------------------------------------------------------------------
def _att_leak_pair(s, scope, w, att_hits, leak_hits):
    """One side scored >=3 in >=att_hits/w games while the OTHER side shipped
    >=3 in >=leak_hits/w.  Either orientation counts (home attacks / away
    leaks, or the mirror) -- "a team scores 3+, another concedes 3+"."""
    if scope == "venue":
        h_rows, a_rows = s["home_venue"], s["away_venue"]
    else:
        h_rows, a_rows = s["home_all"], s["away_all"]
    h_att = count(h_rows, lambda gf, ga: gf >= 3, w) >= att_hits
    a_att = count(a_rows, lambda gf, ga: gf >= 3, w) >= att_hits
    h_leak = count(h_rows, lambda gf, ga: ga >= 3, w) >= leak_hits
    a_leak = count(a_rows, lambda gf, ga: ga >= 3, w) >= leak_hits
    return (h_att and a_leak) or (a_att and h_leak)


def section_over_streak(samples, window, min_n):
    header("8. OVER -- one side scores 3+ in >=2/6 or >=3/6, other ships 3+")
    base = {ln: _tally([over(s, ln) for s in samples]) for ln in (2.5, 3.5, 4.5)}
    print("  baseline: O2.5 %s | O3.5 %s | O4.5 %s" % (base[2.5], base[3.5], base[4.5]))
    print("  the total-goals leg already exists in production, so the final block")
    print("  shows whether this SCORING streak adds anything on top of that gate.\n")
    for scope in ("overall", "venue"):
        for att_hits in (2, 3):
            for leak_hits in (2, 3):
                t = {ln: Tally() for ln in (2.5, 3.5, 4.5)}
                for s in samples:
                    if not _att_leak_pair(s, scope, window, att_hits, leak_hits):
                        continue
                    for ln in t:
                        t[ln].add(over(s, ln))
                if t[2.5].n < min_n:
                    continue
                lbl = ("%s: one side 3+ x%d/6 AND other ships 3+ x%d/6"
                       % (scope, att_hits, leak_hits))
                triple_line(lbl, t[2.5], t[3.5], t[4.5], base[2.5], base[3.5], base[4.5])

    pool = [s for s in samples if _over_gate_proxy(s)]
    base_gate = _tally([over(s, 2.5) for s in pool])
    print("\n  INCREMENTAL on the production Over 2.5 gate proxy: %s" % base_gate)
    for att_hits in (2, 3):
        for leak_hits in (2, 3):
            inside = _tally([over(s, 2.5) for s in pool
                             if _att_leak_pair(s, "overall", window, att_hits, leak_hits)])
            outside = _tally([over(s, 2.5) for s in pool
                              if not _att_leak_pair(s, "overall", window, att_hits, leak_hits)])
            print("    + one side 3+ x%d/6 & other ships 3+ x%d/6:"
                  " with %s | without %s" % (att_hits, leak_hits, inside, outside))

    pool = [s for s in samples if _o35_gate_proxy(s)]
    base_gate = _tally([over(s, 3.5) for s in pool])
    print("\n  INCREMENTAL on the production Over 3.5 gate proxy: %s" % base_gate)
    for att_hits in (2, 3):
        for leak_hits in (2, 3):
            inside = _tally([over(s, 3.5) for s in pool
                             if _att_leak_pair(s, "overall", window, att_hits, leak_hits)])
            outside = _tally([over(s, 3.5) for s in pool
                              if not _att_leak_pair(s, "overall", window, att_hits, leak_hits)])
            print("    + one side 3+ x%d/6 & other ships 3+ x%d/6:"
                  " with %s | without %s" % (att_hits, leak_hits, inside, outside))


# ---------------------------------------------------------------------------
# Section 9: as-implemented (config-driven flags)
# ---------------------------------------------------------------------------
def _btts_both_score_concede(s):
    """The production BTTS Yes filter, read from config (see btts_soccerbase)."""
    w = BTTS_YES_BOTH_SCORE_CONCEDE_WINDOW
    need = BTTS_YES_BOTH_SCORE_CONCEDE_MIN
    for rows in (s["home_all"], s["away_all"]):
        r = rows[:w]
        if sum(1 for _, _, gf, _ in r if gf >= 1) < need:
            return False
        if sum(1 for _, _, _, ga in r if ga >= 1) < need:
            return False
    return True


def _hw_last_meeting_veto(s):
    """The production Home Win H2H veto, read from config (see home_win engine)."""
    if not s["h2h"]:
        return False
    gf, ga = s["h2h"][0][1], s["h2h"][0][2]
    return gf == 0 or gf < ga


def section_wired(samples):
    header("9. AS-IMPLEMENTED -- production flags read from config.py")
    pool = [s for s in samples
            if _btts_gate_proxy(s)
            and not is_cup(s["fixture"]["league"], BTTS_CUP_COMPETITION_KEYWORDS)]
    print("  BTTS_YES_REQUIRE_BOTH_SCORE_CONCEDE = %s (window %d, min %d)"
          % (BTTS_YES_REQUIRE_BOTH_SCORE_CONCEDE,
             BTTS_YES_BOTH_SCORE_CONCEDE_WINDOW, BTTS_YES_BOTH_SCORE_CONCEDE_MIN))
    print("    BTTS gate alone:                                  %s"
          % _tally([btts_yes(s) for s in pool]))
    if BTTS_YES_REQUIRE_BOTH_SCORE_CONCEDE:
        kept = [s for s in pool if _btts_both_score_concede(s)]
        print("    gate AND both-score-both-concede (as implemented): %s   kept %d/%d"
              % (_tally([btts_yes(s) for s in kept]), len(kept), len(pool)))

    fav = [s for s in samples if s["h2h"]
           and not is_cup(s["fixture"]["league"], HW_CUP_COMPETITION_KEYWORDS)
           and _fancied_host(s)]
    print("  HW_H2H_LAST_MEETING_VETO_ENABLED = %s" % HW_H2H_LAST_MEETING_VETO_ENABLED)
    print("    fancied-host pool:                                %s"
          % _tally([home_win(s) for s in fav]))
    if HW_H2H_LAST_MEETING_VETO_ENABLED:
        kept = [s for s in fav if not _hw_last_meeting_veto(s)]
        print("    after last-meeting veto (as implemented):         %s   kept %d/%d"
              % (_tally([home_win(s) for s in kept]), len(kept), len(fav)))


# ---------------------------------------------------------------------------
def main():
    ap = argparse.ArgumentParser(description=__doc__,
                                 formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--section", default="all",
                    choices=["all", "corpus", "over", "over3", "btts", "h2h",
                             "elite", "incremental", "split", "wired"])
    ap.add_argument("--window", type=int, default=6, help="longest recent-form window")
    ap.add_argument("--min-n", type=int, default=25, help="minimum sample size to report")
    ap.add_argument("--split-date", default="2026-12-20")
    args = ap.parse_args()

    fixtures, blocks = load_corpus()
    samples = build_samples(fixtures, blocks, min_games=4)

    if args.section in ("all", "corpus"):
        section_corpus(samples)
    if args.section in ("all", "over"):
        section_over(samples, args.min_n, args.window)
    if args.section in ("all", "btts"):
        section_btts(samples, args.min_n, args.window)
    if args.section in ("all", "h2h"):
        section_h2h(samples)
    if args.section in ("all", "elite"):
        section_elite_audit(samples)
    if args.section in ("all", "incremental"):
        section_incremental(samples)
    if args.section in ("all", "split"):
        section_split(samples, args.split_date)
    if args.section in ("all", "over3"):
        section_over_streak(samples, args.window, args.min_n)
    if args.section in ("all", "wired"):
        section_wired(samples)


if __name__ == "__main__":
    main()
