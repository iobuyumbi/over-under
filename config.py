"""
Central configuration for all prediction engines.
Single source of truth for thresholds, environment settings, and
market-specific constants to prevent drift between sibling predictors.
"""
import os

# =============================================================================
# Environment & Infrastructure (shared by all engines)
# =============================================================================
CACHE_TTL_HOURS = 24
MAX_WORKERS = 4
REQUEST_DELAY_MIN = 2.5
REQUEST_DELAY_MAX = 5.0
MAX_TOTAL_EXPOSURE = 0.25
SHRINKAGE_WEIGHT = 0.60

if os.getenv("CI"):
    MAX_WORKERS = 2
    REQUEST_DELAY_MIN = 4.0
    REQUEST_DELAY_MAX = 8.0

# Soccerbase HTML cache. All four engines scrape the SAME fixture/team pages,
# so they share ONE cache DB: the first engine to fetch a page pays the network
# cost and the rest hit the cache. (run_local.bat runs the engines sequentially,
# so there is no concurrent-write contention.)
SOCCERBASE_CACHE_DB = "soccerbase_cache.db"
OVER25_CACHE_DB = SOCCERBASE_CACHE_DB
HOME_WIN_CACHE_DB = SOCCERBASE_CACHE_DB
BTTS_CACHE_DB = SOCCERBASE_CACHE_DB
OO05_CACHE_DB = SOCCERBASE_CACHE_DB

# =============================================================================
# Tiers & Confidence (defaults — markets may override)
# =============================================================================
TIER_PREMIUM_CUTOFF = 0.62
TIER_SOLID_CUTOFF = 0.54
MIN_DATA_GAMES_DEFAULT = 3

WEIGHT_RULES_DEFAULT = 0.40
WEIGHT_MODEL_DEFAULT = 0.40
WEIGHT_EDGE_DEFAULT = 0.20

# =============================================================================
# Regression & Form (shared across markets)
# =============================================================================
MIN_FORM_HALFLIFE = 3.0
REGRESSION_OVER_STREAK = 5
REGRESSION_UNDER_STREAK = 5
REGRESSION_PENALTY = 0.08

# =============================================================================
# ROI / Weak League Penalties (shared baseline, markets may tweak)
# =============================================================================
WEAK_ROI_MULTIPLIER = 0.82

WEAK_ROI_LEAGUE_KEYWORDS = (
    "swedish allsvenskan", "allsvenskan", "superettan",
    "belarus",
    "k-league", "k league", "korean k-league",
    "league of ireland", "irish", "fai cup",
    "mexican primera", "brazilian serie a",
    "mls", "ecuador", "argentina", "chile primera",
    "peru", "paraguay", "venezuela", "colombia",
)

# =============================================================================
# Over / Under 2.5
# =============================================================================
MAX_OVER_SCORE = 15
MAX_UNDER_SCORE = 12

# Under 2.5 specific caps (from over25tips.com style rules)
UNDER_HOME_SCORED_CAP = 1.2
UNDER_HOME_CONCEDED_CAP = 1.2
UNDER_AWAY_SCORED_CAP = 1.0
UNDER_AWAY_CONCEDED_CAP = 1.0

# Legacy / compatibility caps
UNDER_HOME_TOTAL_6_CAP = 10.0
UNDER_AWAY_TOTAL_6_CAP = 10.0
UNDER_HOME_OVER25_MAX = 3
UNDER_AWAY_OVER25_MAX = 3

# BTTS mini-gates reused inside OU (with thin-data fallbacks)
BTTS_MIN_6 = 3
NON_BTTS_MIN_6 = 3

# One-sided goal volume over the last 6 venue games: the team scored, OR its
# opponent conceded, at least this many goals (either route qualifies). The
# combined "total goals >= 18" rule needs BOTH legs busy; this is the OR case.
OVER_SCORED_OR_CONCEDED_MIN_6 = 10

# over25tips.com's published Over-2.5 ruleset is six conditions. They are already
# scored inside apply_over_algorithm(); this flag additionally makes all six
# MANDATORY — an Over pick only qualifies when every condition holds:
#   H1 home team 7+ goals across its last 3 home matches
#   H2 2 or 3 of the home side's last 3 home matches ended over 2.5
#   A1 away team 7+ goals across its last 3 away matches
#   A2 the away side's previous match had 2+ goals in total
#   A3 the away side scored in 2 or 3 of its last 3 matches
#   A4 2 or 3 of the away side's last 3 away matches ended over 2.5
# DISABLED 2026-12-19: enabling this on 2026-12-15 coincided with Over-2.5 hit-rate
# falling from ~70% to ~48% (settled) while volume dropped ~60%. The six
# conditions are momentum/streak filters that appear to select against Over
# (regression). Re-enable only after a controlled backtest.
O25TIPS_OVER_HARD_GATE = False

# Over-2.5 venue requirement: at least one side must have EVERY one of its last
# venue games (home side at home, away side away) end over 2.5. Judged over the
# longest window on record (6/6, 5/5 or 4/4); fewer than 4 venue games cannot
# satisfy it, and the requirement is skipped when no side has enough data.
# Mirrors the BTTS venue rule (BTTS_YES_REQUIRE_HOT_BTTS_VENUE).
# HELD OFF 2026-12-19: same momentum/regression concern as O25TIPS_OVER_HARD_GATE
# above; kept implemented (helpers + tests) but disabled until backtested.
OVER_REQUIRE_HOT_VENUE = False
OVER_HOT_VENUE_WINDOW = 6
OVER_HOT_VENUE_MIN_GAMES = 4

# Over-2.5 recent-form gate (2026-12-20): BOTH teams' last OVER_LAST6_WINDOW
# matches OVERALL (not venue-specific) must EACH have produced at least
# OVER_LAST6_MIN_TOTAL goals — i.e. a sustained "over 1.5" trend (>= 2 goals a
# game) going into the current fixture. Judged only when a side has at least
# OVER_LAST6_MIN_GAMES overall games on record; a side with thin data cannot
# prove the trend, so it fails the gate (Over is the "safe games" market here).
# This is a momentum/streak style filter, like O25TIPS_OVER_HARD_GATE and
# OVER_REQUIRE_HOT_VENUE above, so it stays config-driven and can be switched
# off if it regresses Over hit-rate.
OVER_REQUIRE_LAST6_OVER15 = True
OVER_LAST6_WINDOW = 6
OVER_LAST6_MIN_TOTAL = 2
OVER_LAST6_MIN_GAMES = 4
# Volume safety valve: how many of the last OVER_LAST6_WINDOW matches must carry
# the trend for a side to pass — for BOTH the overall and the venue check.
# 6 = strict all-six, which only ~23.5% of team samples clear on their own; the
# overall AND venue gates stack on the same fixture, so if the board goes bare
# lower this to 5 (~55% of samples) for a one-line, reversible relaxation.
OVER_LAST6_MIN_HITS = 6
# Also require the venue-specific last-6 (home side's home games / away side's
# away games) to carry the same >= 2 goals trend (2026-12-20).
OVER_REQUIRE_LAST6_OVER15_VENUE = True

# Under-2.5 recent-form gate (2026-12-20): BOTH sides' last 6 OVERALL matches
# AND last 6 VENUE matches must EACH have stayed under 3.5 goals (<= 3) — a
# sustained low-scoring trend. Thin data (< UNDER_LAST6_UNDER35_MIN_GAMES)
# cannot prove the trend, so it fails the gate.
UNDER_REQUIRE_LAST6_UNDER35 = True
UNDER_LAST6_UNDER35_WINDOW = 6
UNDER_LAST6_UNDER35_MAX_TOTAL = 3
UNDER_LAST6_UNDER35_MIN_GAMES = 4

# Lambda thresholds
# Over gate raised 2.75 -> 3.10 (combined-lambda equivalent of a ~60% model
# Over probability). Settled Over 2.5 picks at >=60% model probability have
# historically performed better than the sub-60% tail, and this mirrors the
# hard Over model bar used in the v3/v4 engines. Costs ~25% of Over volume.
MIN_COMBINED_LAMBDA_OVER = 3.10
MAX_COMBINED_LAMBDA_UNDER = 2.15
PREMIUM_COMBINED_LAMBDA_OVER = 3.30
PREMIUM_COMBINED_LAMBDA_UNDER = 2.00

# Weak-league lambda adjustments (OU specific)
WEAK_ROI_OVER_LAMBDA_BOOST = 0.30
WEAK_ROI_UNDER_LAMBDA_REDUCTION = 0.20

# OU H2H rates
OU_H2H_MAX_LOOKBACK = 6
OU_H2H_MIN_MEETINGS = 3
OU_H2H_OVER_BLOCK_RATE = 0.33
OU_H2H_UNDER_BLOCK_RATE = 0.67

# Structural hardening (2026-12-19) — applied to BOTH Over and Under 2.5.
# These are data-volume/quality floors, NOT momentum or streak filters (those
# caused the earlier Over 70%->48% regression). Rationale: thin-data leniency
# let low-sample picks qualify (min bar fell as far as 6/15 Over, 5/12 Under),
# and the recent Under losers clustered in low-data leagues.
#   * Each side must have at least this many games in BOTH the venue window and
#     the overall window before an OU pick may qualify.
OU_MIN_DATA_GAMES = 4
#   * Thin data may lower the min rule-score bar by at most this much.
OU_THIN_DATA_SCORE_GAP_CAP = 2

# Under-2.5 quality bar: the Under side is a rare, losing lane (10W/14L,
# 41.7% settled) that fires on borderline signals.  Add this many extra Under
# rules to the minimum rule-score before an Under may publish, so only a very
# strong under signal qualifies (fewer, stronger Under picks).  Raised 2 -> 3
# on 2026-12-27 (with the config set at 2 the lane still ran 41.7%), so Under
# now needs a near-perfect rule card.  The Over bar is deliberately untouched.
# Set 0 to disable.
UNDER_MIN_SCORE_BUMP = 3

# Under-2.5 hard rules (2026-12-27).  The backtest has no Under `prob` history
# to sweep, so the bar is raised structurally instead: every Under window
# (last-3 venue, last-6 venue, overall) must be perfect, and the combined
# expected-goals lambda must sit inside the premium band rather than merely
# under the loose Under cap.  Both default on; set a flag False to relax it.
UNDER_REQUIRE_PERFECT = True
UNDER_REQUIRE_LOW_LAMBDA = True

# ── "Elite" lanes: model-probability floor (2026-12-31) ───────────────────
# Every "Elite 90%+/strict 100%" lane (Under/Over, BTTS Yes/No, Home Win,
# Team Score home/away) is a FORM pattern gate with no probability check, so it
# was publishing picks well below its banner -- e.g. an oo05_elite home pick at
# 83.5% (C Palace vs Bournemouth, lost 0-2), a Home-Win elite at 82.9% (lost
# 1-1) and BTTS elite picks at 39-52%. ELITE_MIN_PROB is required ON TOP of
# each pattern gate so the label is true: a pick only enters an Elite lane when
# its model probability also clears this floor.
ELITE_MIN_PROB = 0.90

# The floor only went live on this run; picks recorded before it pre-date the
# gate (they were published on the pattern alone). The combined Elite slate
# splits the record on this timestamp so the "since floor" cohort -- the one the
# 100% target is actually measured against -- is not dragged down by those
# older, ungated picks.
ELITE_MIN_PROB_SINCE = "2026-12-31T00:00:00"

# ── Under "Elite" lane (>=90% target, 2026-12-30) ─────────────────────────
# Built from the same Dec-2026 Soccerbase scenario backtest used for the other
# elite lanes. Under 2.5 was the ONLY one of the five core markets (Under /
# Over / BTTS Yes / BTTS No / Home Win) whose result could be pushed past 90%
# on a usable sample -- the rest are near coin-flips (base rates 42-54%) and
# cap out around 77-82%. The winning gate is a scoring mismatch on the sides:
#   * the HOME side has stayed quiet -- total goals <= 2 in at least
#     UNDER_ELITE_HOME_UNDER25_MIN of its last UNDER_ELITE_HOME_WINDOW games
#     overall (a sustained low-scoring host), AND
#   * the AWAY side is solid end-to-end -- scoring >= UNDER_ELITE_AWAY_GF_MIN
#     per game AND conceding <= UNDER_ELITE_AWAY_GA_MAX per game over its last
#     UNDER_ELITE_HOME_WINDOW overall games.
# Backtest (cup ties dropped): 28/29 = 96.6% (train 100%, chronological
# holdout 91.7%). The lane publishes separately under its own block; the value
# Under tiers are never loosened by it (see under_elite_gate()).
UNDER_ELITE_ENABLED = True
UNDER_ELITE_HOME_WINDOW = 10
UNDER_ELITE_HOME_UNDER25_MIN = 8   # total goals <=2 in >=8 of last 10 overall
UNDER_ELITE_AWAY_GF_MIN = 1.2      # away scored >=1.2/game overall
UNDER_ELITE_AWAY_GA_MAX = 1.0      # away conceded <=1.0/game overall
UNDER_ELITE_MIN_GAMES = 8          # need >=8 overall games per side to judge

# ── Over "Elite" lane (>=90% target, 2026-12-30) ──────────────────────────
# The Over-2.5 loss pattern from the published picks is a COLD side: the market
# is a near coin-flip (52.2% base) and bleeds whenever either team arrives
# low-scoring. Curbing it means demanding BOTH sides be genuinely high-scoring
# overall AND that the host -- a near-certain scorer -- was blanked in its most
# recent game (a short-term dip that reverts toward its own mean):
#   * combined recent scoring (home gf/game + away gf/game, last
#     OVER_ELITE_WINDOW overall each) >= OVER_ELITE_COMB_GF_MIN, AND
#   * the home side scored in >= OVER_ELITE_HOME_SCORED_MIN of its last
#     OVER_ELITE_WINDOW overall games, AND
#   * the home side is on a zero scoring streak (blanked last time out).
# Backtest (cup ties dropped, chronological 60/40): 15/16 = 93.8% overall
# (train 90.9%, holdout 100%). Rare on purpose (~1-2 picks/week). The lane
# publishes separately; the value Over tiers are never loosened by it.
OVER_ELITE_ENABLED = True
OVER_ELITE_WINDOW = 10
OVER_ELITE_COMB_GF_MIN = 3.4      # home gf/game + away gf/game over last 10
OVER_ELITE_HOME_SCORED_MIN = 0.9  # home scored in >=90% of last 10 overall
OVER_ELITE_MIN_GAMES = 8          # need >=8 overall games per side to judge

# =============================================================================
# Home Win
# =============================================================================
HOME_WIN_DEFAULT_ODDS = 2.80
HOME_WIN_SHRINKAGE_WEIGHT = 0.65          # intentional slight difference from OU default 0.60
HOME_WIN_CACHE_TTL_HOURS = 24             # unified TTL with the rest

MAX_HOME_WIN_SCORE = 11
HW_MIN_DATA_GAMES = 3
HW_WEIGHT_RULES = 0.40
HW_WEIGHT_MODEL = 0.40
HW_WEIGHT_EDGE = 0.20
# All-time calibration showed Home Win tiers barely separate:
# Premium 66.7% (n=9) / Solid 67.9% (n=56) / Watchlist 65.4% (n=272).
# The 🔥 label carried no extra signal, so raise the Premium bar to make it
# genuinely selective (rarer + stronger). This only relabels picks — every
# qualifying pick still publishes, just under a more honest header.
HW_TIER_PREMIUM_CUTOFF = 0.66
HW_TIER_SOLID_CUTOFF = 0.53
HW_MIN_MODEL_PROB = 0.55
HW_MIN_STRENGTH_GAP = 0.12
HW_HALFLIFE = 3.0

# Watchlist (close-calls) lane: home-win near-misses that fell short of the
# Solid bar or were demoted by a veto. Retired after the December review:
# the lane slipped to 55.5% (n=220) vs 68.4% (n=171) the month before, while
# perfect/qualified held up. With this off, only perfect + qualified publish.
HW_ALLOW_WATCHLIST = False

# ── Home "Elite" lane (>=90%-win-rate target) ─────────────────────────────
# Built from a 4,188-match scenario backtest (Soccerbase results, Dec 2026).
# Every probability-based cut failed: the prob>=82 "banker" lane hit only
# 55.3% (n=389) and 53% of its losses were DRAWS. The only gate that cleared
# 90% was a home-dominance / away-weakness MISMATCH — a host that wins AT HOME
# against a visitor that loses AWAY, behind a solid home defence.
# Backtest (non-cup): 11W-0L-1D = 91.7% (n=12, ~6 picks/week).
# The lane publishes separately; value picks are never loosened by it.
HW_ELITE_ENABLED = True
HW_ELITE_WINDOW = 6             # judge on the last 6 matches per side
HW_ELITE_HOME_WIN_RATE = 0.83   # home won >=5 of last 6 AT HOME
HW_ELITE_HOME_GA_MAX = 3        # conceded <=3 goals across those 6 home games
HW_ELITE_AWAY_LOSS_RATE = 0.80  # away lost >=80% of its last 5 AWAY games
HW_ELITE_MIN_GAMES = 4          # need >=4 matches per side to judge

# "Home banker" lane: a SEPARATE, additive block for home teams the model rates
# very highly (strong home favourite) that the value rules did NOT qualify —
# e.g. they missed the 9/11 rule-score bar or were knocked out by a veto. These
# are shown apart from the value picks and tracked in their own list, so the
# value model is never loosened. None of this changes which picks qualify.
# RETIRED (kept for reference): the prob-only banker lane settled at 55.3%
# (n=389) with 53% of losses ending in draws — the exact losses the Elite lane
# replaces. Set HW_BANKER_ENABLED=True to bring it back.
HW_BANKER_ENABLED = False
HW_BANKER_MIN_PROB = 82.0

# Strong-favourite override: a genuinely dominant home side (very high model
# prob AND a big strength gap) may skip the two shootout guards (draw-risk /
# leaky-home-hot-away) and clear the rule-score bar by one point. Marginal
# favourites keep every guard, so this only promotes the top end.
# Added after Viking 3-0 HamKam (2026-12-13, Eliteserien): 92.9% prob and a
# 0.64 strength gap, yet the shootout vetoes plus an 8/11 score demoted a
# winner to the banker lane.
HW_STRONG_FAVOURITE_MIN_PROB = 88.0
HW_STRONG_FAVOURITE_MIN_GAP = 0.45
HW_STRONG_FAVOURITE_SCORE_TOLERANCE = 1

HW_WEAK_ROI_LEAGUE_KEYWORDS = (
    "swedish allsvenskan",
    "allsvenskan",
    "belarus",
    "k-league 1",
    "k league 1",
    "korean k-league 1",
    "league of ireland",
    "fai cup",
    "mexican primera apertura",
    "brazilian serie a",
    "mls",
    "peru", "paraguay", "venezuela", "colombia",
)
HW_WEAK_ROI_MULTIPLIER = 0.82

# Cup / European competitions: Home Win is chronically weaker here. All-time
# settled HW picks split LEAGUE 69.8% (n=225) vs CUP/EURO 56.8% (n=81) — a 13pp
# gap driven by two-legged ties, rotation and quality mismatches that blunt home
# advantage (draws inflate ~1.5x).
HW_CUP_COMPETITION_KEYWORDS = (
    "cup", "copa", "coupe", "trophy", "pokal",
    "europa", "conference league", "champions league",
)
# 2026-12-19: hard-drop cup/European Home Win picks instead of only taxing them.
# The 12/01-19 dip was almost entirely cup/European ties (1 win in 11 = 9.1%
# during 12/15-19) versus ~60% domestically, so these are excluded from every
# lane (value, watchlist and banker) rather than softened into Watchlist. When
# False the old behaviour returns: tax the confidence score via HW_CUP_MULTIPLIER.
HW_DROP_CUP_COMPETITIONS = True
HW_CUP_MULTIPLIER = 0.85
HW_REGRESSION_WIN_STREAK = 5
HW_REGRESSION_PENALTY = 0.08
HW_H2H_MIN_MEETINGS = 2
HW_H2H_MAX_LOOKBACK = 6
HW_H2H_AWAY_WIN_RATIO = 2.0
HW_H2H_MIN_AWAY_WINS_FOR_ADVANTAGE = 2

# H2H last-meeting veto (2026-12-31 backtest, backtest_patterns.py section 4):
# on the fancied-host pool, dropping picks where the host was BLANKED in, or
# LOST, the most recent head-to-head meeting raised the win rate 51.2% -> 59.5%
# (kept 84 of 168). The chronological split holds -- host blanked last meeting
# 28.3% train / 37.2% holdout, host lost last meeting 34.8% / 36.7%, both far
# under the ~40% pool baseline, i.e. these are genuine losers, not noise.
# Applies only where a prior meeting is recoverable from the form blocks
# (~29% of fixtures).  Set False to disable the veto.
HW_H2H_LAST_MEETING_VETO_ENABLED = True

# =============================================================================
# BTTS (Both Teams To Score)
# =============================================================================
MAX_BTTS_YES_SCORE = 14
MAX_BTTS_NO_SCORE = 14
# (BTTS_MIN_6 / NON_BTTS_MIN_6 already defined in OU section above)

MIN_COMBINED_LAMBDA_BTTS_YES = 2.50
MAX_COMBINED_LAMBDA_BTTS_NO = 2.80
# Premium 🔥 for BTTS also demands a decisive lambda split (raised from 2.90/
# 2.20): the 🔥 label should only appear when the scoreline profile is clearly
# lopsided, not on near-coin-flip games.
PREMIUM_COMBINED_LAMBDA_BTTS_YES = 3.05
PREMIUM_COMBINED_LAMBDA_BTTS_NO = 2.05

DEFAULT_ODDS_BTTS_YES = 1.90
DEFAULT_ODDS_BTTS_NO = 1.85

# over25tips.com official BTTS point algorithm
MIN_O25TIPS_BTTS_YES_POINTS = 7.0
MAX_O25TIPS_BTTS_NO_POINTS = 3.0
O25TIPS_FORM_WINDOW = 6

# BTTS Yes venue "heat" requirement — RETIRED in favour of the BTTS venue rule
# below (which matches this market's intent better). The helper is still computed
# and recorded for telemetry, but this flag is off so it no longer gates a pick.
BTTS_YES_REQUIRE_HOT_VENUE = False
BTTS_HOT_VENUE_WINDOW = 6
BTTS_HOT_VENUE_MIN_GAMES = 4

# BTTS Yes venue requirement (the active one): at least one side must have EVERY
# one of its last venue games (home side at home, away side away) end with BOTH
# teams scoring. Judged over the longest window on record (6/6, 5/5 or 4/4);
# fewer than 4 venue games cannot satisfy it, and the requirement is skipped
# when no side has enough data.
BTTS_YES_REQUIRE_HOT_BTTS_VENUE = True

# Cup / European hard drop (2026-12-30).  Settled BTTS Yes picks split
# CUP 42.3% (11W-15L, n=26, CP-low 25.5%) against LEAGUE 64.0% (119W-67L,
# n=186) -- the same blunting effect already documented for Home Win and
# Team-to-score (two-legged ties, rotation, quality mismatches).  The older
# _cup_mismatch_veto only blocked cups carrying a >=1.8x lambda gap and its
# keyword list ("cup", "trophy", "shield", "challenge") missed copa / coupe /
# europa / beker, so most cup picks still published.  With this on, a cup tie
# publishes on neither side.  The BTTS No cup sample is tiny (n=5) and
# neutral, but the flag stays market-wide to mirror HW_DROP_CUP_COMPETITIONS
# and OO05_DROP_CUP_COMPETITIONS.  Set False to restore the veto-only
# behaviour.
BTTS_CUP_COMPETITION_KEYWORDS = (
    "cup", "copa", "coupe", "trophy", "pokal",
    "europa", "conference league", "champions league",
    "beker", "kupa", "puchar", "taça",
)
BTTS_DROP_CUP_COMPETITIONS = True

BTTS_WEIGHT_RULES = 0.40
BTTS_WEIGHT_MODEL = 0.40
BTTS_WEIGHT_EDGE = 0.20
# BTTS is the weakest market (all-time 57.7%) and its 🔥 label was noise:
# Premium 60.9% (n=23) vs Solid 57.1% (n=140) — barely separated. Raising the
# Premium cutoff from 0.62 to 0.68 reserves 🔥 for only the very strongest
# BTTS signals; the rest stay Solid/Watchlist. Purely a relabel — no pick is
# dropped.
BTTS_TIER_PREMIUM_CUTOFF = 0.68
BTTS_TIER_SOLID_CUTOFF = 0.54
# BTTS No quality bar: the No side is the drag (55.9% settled, n=118) versus
# Yes at 60.6%.  Add this many extra No rules to the minimum rule-score so the
# weak mid-tier stops publishing and only the stronger No signals ship.
# Raised 1 -> 2 on 2026-12-27 after the No side stayed sub-56% with the bump
# at 1.  The Yes bar is untouched.  Set 0 to disable.
BTTS_NO_MIN_SCORE_BUMP = 2
# BTTS model-probability floor (2026-12-27, raised 2026-12-30).  The backtest
# shows BTTS win% rises cleanly with the model probability (P(both score) for
# Yes, P(not both) for No) — the sweep is monotone on both sides, so this is a
# real signal rather than tier noise:
#   Yes  all 61.3% -> >=70 67.3% (n=98) -> >=72 70.5% (n=78) -> >=75 72.0% (n=50)
#   No   all 58.3% -> >=70 59.5% (n=74) -> >=72 63.6% (n=55) -> >=75 77.1% (n=35)
# The 0.70 floor was not enough: picks recorded after the 12/27 gate still ran
# 35.7% on the Yes side (5W-9L, n=14), the weakest lane in the book, so the
# floor moves to 0.75.  Borrowed from overunder-v2, which gates every market on
# a numeric confidence floor.  A pick must clear this on its own side's
# probability (0..1 scale).  Set 0 to disable.
BTTS_MIN_MODEL_PROB = 0.75
BTTS_MIN_DATA_GAMES = 5
BTTS_MIN_FORM_HALFLIFE = 3.0

BTTS_WEAK_ROI_LEAGUE_KEYWORDS = (
    "swedish allsvenskan", "allsvenskan", "superettan",
    "belarus",
    "k-league", "k league", "korean k-league",
    "league of ireland", "irish", "fai cup",
    "mexican primera", "brazilian serie a",
    "mls", "ecuador", "argentina", "chile primera",
    "peru", "paraguay", "venezuela", "colombia",
)
BTTS_WEAK_ROI_MULTIPLIER = 0.82

BTTS_H2H_MAX_LOOKBACK = 6
BTTS_H2H_MIN_MEETINGS = 3
BTTS_H2H_YES_BLOCK_RATE = 0.33
BTTS_H2H_NO_BLOCK_RATE = 0.67

# ── BTTS "Elite" lanes (>=90% target, 2026-12-30) ─────────────────────────
# Both BTTS sides are near coin-flips on their own (Yes 51.9%, No 48.1%), and
# the published picks lose exactly where form says they should: Yes dies when a
# side fails to score, No dies when a side can't be kept off the board. Two
# strict mismatch scenarios clear 90% on the Dec-2026 backtest (cup-free,
# chronological 60/40):
#
# BTTS Yes -- both sides live in both-teams-scored games AND attack well:
#   * BOTH sides scored (in both halves) in >= BTTS_YES_ELITE_BTTS_MIN of their
#     last BTTS_YES_ELITE_WINDOW overall games, AND
#   * BOTH sides average >= BTTS_YES_ELITE_GF_MIN goals/game over that window.
# Backtest: 11/12 = 91.7%. CAVEAT: n is small and the holdout slice is a single
# match, so this lane is an experiment to be measured, not a proven edge.
#
# BTTS No -- a strong visiting attack meets a quiet host:
#   * away side averages >= BTTS_NO_ELITE_AWAY_GF_MIN goals/game AND scored in
#     >= BTTS_NO_ELITE_AWAY_SCORED_MIN of its last window games, AND
#   * the home side's games stayed under 2.5 goals in >=
#     BTTS_NO_ELITE_HOME_U25_MIN of its last window games (a low-event host).
# Backtest: 10/11 = 90.9% (train 100%, holdout 85.7%).
BTTS_YES_ELITE_ENABLED = True
BTTS_YES_ELITE_WINDOW = 10
BTTS_YES_ELITE_BTTS_MIN = 0.8   # both sides BTTS'd in >=80% of last 10
BTTS_YES_ELITE_GF_MIN = 1.8     # both sides scored >=1.8/game over last 10
BTTS_NO_ELITE_ENABLED = True
BTTS_NO_ELITE_WINDOW = 10
BTTS_NO_ELITE_AWAY_GF_MIN = 1.8      # away scored >=1.8/game over last 10
BTTS_NO_ELITE_AWAY_SCORED_MIN = 0.9  # away scored in >=90% of last 10
BTTS_NO_ELITE_HOME_U25_MIN = 0.8     # home under 2.5 in >=80% of last 10
BTTS_ELITE_MIN_GAMES = 8             # need >=8 overall games per side to judge

# BTTS Yes "both score AND both concede" requirement (2026-12-31 backtest,
# backtest_patterns.py sections 3 & 7).  On fixtures already clearing the BTTS
# gate, adding "BOTH sides scored in >=4 of their last 5 OVERALL games AND
# conceded in >=4 of their last 5" lifted the win rate 51.9% -> 65.0% (n=60 vs
# the 489 without); the stricter both-scored>=3/4 & conceded>=4/4 reached 76.2%.
# The chronological split holds (with-signal train 67.9% / holdout 50.0% vs
# gate-only 52.6% / 44.2%).  This is a HARD requirement on the Yes lane, so it
# cuts volume sharply as well as raising the hit rate.  Set False to disable.
BTTS_YES_REQUIRE_BOTH_SCORE_CONCEDE = True
BTTS_YES_BOTH_SCORE_CONCEDE_WINDOW = 5
BTTS_YES_BOTH_SCORE_CONCEDE_MIN = 4

# =============================================================================
# OO.5 Team Goals (Over 0.5 Team Goal)
# =============================================================================
OO05_DEFAULT_ODDS_HOME = 1.45
OO05_DEFAULT_ODDS_AWAY = 1.55
OO05_MAX_TOTAL_EXPOSURE = 0.20
OO05_SHRINKAGE_WEIGHT = 0.55
OO05_MIN_DATA_GAMES = 3
OO05_MAX_SCORE = 12

# Streak gates (team scoring)
OO05_OVERALL_STREAK_10 = (8, 10)
OO05_OVERALL_STREAK_12 = (9, 12)
# Venue branch demands a perfect record: the backed side must have scored in
# every one of its venue games (home team at home, away team away), judged over
# the longest window on record.  Short but perfect records count: 6/6, 5/5 or
# 4/4.  Fewer than four venue games and the overall branch takes over.
OO05_VENUE_STREAK_6 = (6, 6)
OO05_VENUE_STREAK_5 = (5, 5)
OO05_VENUE_STREAK_4 = (4, 4)

# Defence gates (opponent conceding) — HARD VETO
OO05_OPP_VENUE_LEAK_5 = (4, 5)
OO05_OPP_OVERALL_LEAK_10 = (8, 10)
OO05_OPP_VENUE_ELITE_5 = (5, 5)
OO05_OPP_OVERALL_ELITE_10 = (10, 10)

OO05_WEAK_ROI_KEYWORDS = (
    "youth", "u17", "u19", "u20", "u21", "amateur", "friendly",
    "pre-season", "copa do brasil sub", "qualification preliminary",
    "women reserve", "reserve", "academy", "trial", "exhibition",
)
OO05_WEAK_ROI_MULTIPLIER = 0.85

# Cup / European ties are also weaker for team-to-score: often two-legged,
# rotated or a quality mismatch, which blunts the "team scores" edge. Settled
# cup picks over 2026-12-08..19 hit ~71% vs ~81% domestically (12/15-19: 63%
# vs 84%). Hard-drop them like Home Win; set False to restore the old
# behaviour (cups were not specially treated before, only generic weak-ROI).
OO05_CUP_COMPETITION_KEYWORDS = (
    "cup", "copa", "coupe", "trophy", "pokal",
    "europa", "conference league", "champions league",
    # Foreign cup names that the English keywords above miss. A single miss
    # ("NETHERLANDS: KNVB Beker") was the ONLY loss in the 12/12 Team Score
    # Elite backtest, so these matter: beker (NED), kupa (SLA/Balkan),
    # puchar (POL), taça (POR).
    "beker", "kupa", "puchar", "taça",
)
OO05_DROP_CUP_COMPETITIONS = True

# ── Team-to-score "Elite" lane (100% target) ───────────────────────────────
# Backtested on 2,479 judged matches (pre-match form rebuilt from
# soccer_team_form, cups dropped).  The plain rulebook sits ~80%; the ONLY gate
# that reached a perfect record was a near-certain scoring mismatch on the HOME
# side: the host scored in each of its last OO05_ELITE_HOME_STREAK games and the
# visitor conceded in ALL of its last away games.
#   home streak 12 + opponent conceded 5/5 away -> 12W-0L = 100% (~1 pick/week)
#   home streak 10 + opponent conceded 5/5 away -> 21W-2L =  91%
# An away version of the same gate tops out lower (see the away sub-lane below).
# See oo05_elite_gate(); value picks are never loosened by it.
OO05_ELITE_ENABLED = True
OO05_ELITE_HOME_STREAK = 12     # home side scored in each of its last N matches
OO05_ELITE_OPP_VENUE_LEAK = (5, 5)  # opponent conceded in n of its last m AWAY games

# Away sub-lane (strict; same 100% target).  Away sides are structurally weaker
# than hosts, so the plain away version of the gate tops out ~95% (n=20).  The
# ONLY away gate that reached a perfect record hugs both conditions hard: the
# visitor scored in each of its last OO05_ELITE_AWAY_STREAK away games AND the
# host conceded in ALL OO05_ELITE_AWAY_OPP_OVERALL_LEAK of its last matches
# (overall).  Backtest: away streak 6 + host leak 12/12 -> 9W-0L = 100% (n=9).
# A 5-game streak (also host 12/12) started 14/14 but slipped to 15/16 = 93.8%
# once new results arrived (THAILAND: Thai League 1 2-0 broke it), so the streak
# is held at 6 to keep the lane perfect.  Loosening the host leak to 10/10
# drops to 18/19 = 94.7%.
OO05_ELITE_AWAY_ENABLED = True
OO05_ELITE_AWAY_STREAK = 6          # away side scored in each of its last N AWAY games
OO05_ELITE_AWAY_OPP_OVERALL_LEAK = (12, 12)  # host conceded in n of its last m (overall)

OO05_WEIGHT_RULES = 0.45
OO05_WEIGHT_MODEL = 0.35
OO05_WEIGHT_EDGE = 0.20

OO05_TIER_PREMIUM_CUTOFF = 0.65
OO05_TIER_SOLID_CUTOFF = 0.55

# =============================================================================
# BASKETBALL  (Home Win  &  4th Quarter Under)
# =============================================================================
BBALL_CACHE_DB = "basketball_cache.db"
BBALL_RESULTS_DB = "basketball_results.db"

# Minimum games of form history before a team's numbers are trusted.
# The Flashscore day feed only reaches ~8 days back, so a team typically has
# 2-4 games in the store; 2 is the floor that still gives a usable signal.
BBALL_MIN_DATA_GAMES = 2

# Shrinkage: pull a team's raw stats this far toward the league average so a
# thin sample (early season) cannot masquerade as a real edge.
BBALL_SHRINKAGE_WEIGHT = 0.55

# ----- Home Win -----
# 2026-12-30 backtest (_bball_audit.py, 944 major-league fixtures replayed
# with date-filtered form): the published set is prob-driven, and the
# probability bands ran 0.68->89.9%, 0.72->92.2%, 0.75->97.3%.  The floor was
# raised 0.68 -> 0.72 to hold the whole lane at 90%+ (92.2%, n=64).
BB_HW_MAX_SCORE = 10
BB_HW_MIN_DATA_GAMES = 2
BB_HW_MIN_MODEL_PROB = 0.72
BB_HW_MIN_STRENGTH_GAP = 4.0          # avg point-diff edge (home - away)
BB_HW_TIER_PREMIUM_CUTOFF = 0.75      # 0.75+ ran 97.3%
BB_HW_TIER_SOLID_CUTOFF = 0.72
BB_HW_BANKER_MIN_PROB = 0.82

# Form gate: favour a home side whose recent win rate clears this bar, against
# an opponent below it.  Mirrors the football "favourite >50% vs <50%" rule.
BB_HW_HOME_WIN_PCT_MIN = 0.55
BB_HW_AWAY_WIN_PCT_MAX = 0.50

# ----- 4th Quarter Under -----
# Fixed Q4 under lines (combined Q4 points, both teams).  Every qualifying
# fixture is scored against each of these lines and gets one pick per line that
# clears the edge/probability gates, so a subscriber can take whichever line
# their bookmaker offers.  40 is the tight (most selective) line, 43 the next
# one out.  Each line is tracked separately (see prediction_tracker.bb_q4_under_key).
#
# The 51 line was dropped 2026-12-19 because it is so loose that almost every
# fixture cleared it, flooding the report with low-value 51 rows.  It is back on
# 2026-12-31, but gated on a high probability floor (0.92, see below) instead of
# the loose global gate -- at that floor it is not a flood, it is the single
# strongest band in the whole record: settled history shows Q4 Under 51 at
# >=94% ran 74-0 and at >=92% ran 93-1.  The SURE block (see SURE_Q4_MIN_PROB)
# surfaces exactly those picks.
BB_Q4_LINES = (40.0, 43.0, 51.0)
BB_Q4_MAX_SCORE = 10
BB_Q4_MIN_DATA_GAMES = 2
# Model probability that the combined Q4 total lands under the line.
BB_Q4_MIN_MODEL_PROB = 0.58
BB_Q4_TIER_PREMIUM_CUTOFF = 0.72
# Solid cutoff raised 0.62 -> 0.66 on 2026-12-27: the qualified tier ran only
# 66.0% (n=100) against 87.8% for perfect.  Raised again 0.66 -> 0.72 on
# 2026-12-27 (same day): the backtest shows the whole sub-premium band still
# drags (prob>=70 -> 87.4%, the 0.66-0.72 Solid picks ~66%), so Q4 Under is now
# Premium-only -- with BB_ALLOW_WATCHLIST off, anything below the Premium cutoff
# falls to the retired lane and is dropped.
BB_Q4_TIER_SOLID_CUTOFF = 0.72

# How far under the line the combined expected Q4 total must sit for the edge
# to count (points of buffer).
BB_Q4_EDGE_BUFFER = 2.0

# Per-line overrides for the two gates above.  The tight 40 line sits near the
# league-average expected Q4 total, so its model under-probability is
# structurally lower than the looser lines'; a single threshold tuned for a
# loose line would starve it.  These looser values let the tighter lines
# surface.  Any line not listed here falls back to BB_Q4_MIN_MODEL_PROB /
# BB_Q4_EDGE_BUFFER.
# The 43 edge buffer was raised 1.5 -> 2.0 after Slavia Prague ERA NBK vs NH
# Ostrava (2026-12-14) cleared 43 by only +1.7 on a 2-game cross-competition
# sample and lost; 43 picks now need a real margin, not a coin-flip.
#
# 2026-12-30 backtest (_bball_audit.py, 838 major-league fixtures replayed with
# date-filtered form): the per-line probability floor is the dominant gate --
# once it clears ~0.78 the edge buffer is slack, so it is no longer the lever.
# Q4 Under 40 ran 44.4% overall; prob>=0.78 -> 88.9%, and prob>=0.80 -> 83.9%
# (the tail past 0.78 is thin and noisier).  Q4 Under 43 ran 54.9%; prob>=0.78
# -> 90.2%, prob>=0.80 -> 92.1%, prob>=0.85 -> 93.6%.  Floors were therefore
# raised: 40 -> 0.78 (paired with the history gate below), 43 -> 0.80 (a
# comfortable margin over the 90% bar at 92.1%, n=140).
#
# 2026-12-31 re-tune.  The recorded cohorts by probability band showed the line
# 40 picks are the weakest in the lane (prob>=85 -> 70.0%, n=10; the >=88 band
# is 50%, n=4), so 40 is now effectively retired unless it clears a very high
# bar (0.92).  The 51 line is gated at 0.92, which its record fully supports
# (>=92 -> 98.9% over 94, >=94 -> 100% over 74).
BB_Q4_LINE_MIN_MODEL_PROB = {40.0: 0.92, 43.0: 0.80, 51.0: 0.92}
BB_Q4_LINE_EDGE_BUFFER = {40.0: 1.0, 43.0: 2.0}

# The tight 40 line tops out just below the 90% bar on the model probability
# alone (prob>=0.78 -> 88.9%, n=45).  Requiring BOTH teams to have landed the
# combined Q4 under 40 in at least this share of their recent games lifts that
# same band to 91.9% (n=37); the band below 0.6 only reaches 88.9%, so the gate
# is worth the small volume cost.  Keyed by line like the other overrides; a
# line absent here carries no such gate.  (The 43 line already clears 90% on
# probability alone, so it is not listed.)
BB_Q4_LINE_MIN_HIST_U40_RATE = {40.0: 0.6}

# ----- SURE block: the settled-100% bands, surfaced as one headline list -----
# The two sports' full settled history splits cleanly by probability, and two
# bands are unblemished:
#   * BB Q4 Under at >=96%  -> 56 wins, 0 losses (100%); on the 51 line, all of
#     them.  (The wider >=94% band is 74-1, 98.7%, so 0.96 is where the record
#     is literally perfect.)
#   * BB Home Win at >=85%  -> 5 wins, 0 losses (100%; small sample).
# Picks clearing either bar are collected into a "SURE" block at the top of the
# Telegram board so the near-100% output is visible at a glance.  These are
# selection thresholds only -- they do not change what the engines generate,
# they just pick the proven bands back out of the published card.
SURE_Q4_MIN_PROB = 0.96
SURE_BB_HW_MIN_PROB = 0.85

# Watchlist (the weakest tier).  Both basketball markets' "close" picks have
# been their weakest performers (Q4 Under ~70%, Home Win ~61%, against the
# Solid/Premium tiers), so the lane is dropped entirely -- a pick that fails to
# clear the Solid cutoff is not published instead of being shipped as 👀
# Watchlist.  Set True to bring the low-confidence lane back.
BB_ALLOW_WATCHLIST = False

# How many days either side of a pick's date settlement will search the local
# results store for its final score.  A late US tip-off can be stamped on the
# next calendar day, and a postponed fixture slips by a day or two; a 1-day
# window left such picks pending forever.  Mirrors the football
# SETTLEMENT_RESCHEDULE_WINDOW_DAYS so the two sports settle alike.
BB_SETTLEMENT_MATCH_WINDOW_DAYS = 3

# =============================================================================
# World football (Flashscore-backed extra leagues)
# =============================================================================
# The football predictors normally scrape Soccerbase, which only lists a
# rotating subset of European/American competitions.  For the remaining
# worldwide leagues (Egypt, Oman, Morocco, Saudi, etc. and the long tail) we
# use Flashscore's free day feed for fixtures plus a forward-accumulated local
# results store (soccer_results.db) for team form -- the same pattern as
# basketball_data.py.  Activated per-run with the SOCCER_SOURCE=flashscore env
# var; the default (soccerbase) is unchanged.
SOCCER_FEED_URL = "https://global.flashscore.ninja/2/x/feed/f_1_{day}_3_en_1"
SOCCER_RESULTS_DB = "soccer_results.db"
SOCCER_MAX_DAYS_BACK = 8
# The day feed also serves a few days ahead, which the engines' publish-ahead
# window (--publish-days) needs.  Beyond this the feed returns nothing.
SOCCER_MAX_DAYS_FORWARD = 7

# Per-fixture feed: each of the two teams' recent matches plus their head-to-
# head history.  This is what gives the world pass real form on day one -- the
# day feed alone only ever holds ~8 days, i.e. about one game per team.
SOCCER_H2H_URL = "https://global.flashscore.ninja/2/x/feed/df_hh_1_{match_id}_3_en_1"
SOCCER_H2H_MAX_PER_TEAM = 12
SOCCER_H2H_DELAY = 0.15

# Competitions dropped from the world pass (youth / reserve / friendlies noise).
# Women's leagues are kept.
WORLD_SOCCER_EXCLUDED_KEYWORDS = (
    "u15", "u16", "u17", "u18", "u19", "u20", "u21", "u22", "u23",
    "youth", "reserve", "espoirs", "academy", "friendl",
)
