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

# Lambda thresholds
# Over gate 2.75 -> 3.10 -> 2.95. 3.10 (~60% model Over prob) cut ~25% of
# volume for a modest hit-rate gain; 2.95 restores a chunk of that volume
# while staying above the 2.75 that was too loose. Premium Over stays strict
# at 3.30 so the top tier is unaffected. Track the hit-rate delta against the
# back-test before moving this again.
MIN_COMBINED_LAMBDA_OVER = 2.95
MAX_COMBINED_LAMBDA_UNDER = 2.15
PREMIUM_COMBINED_LAMBDA_OVER = 3.30
PREMIUM_COMBINED_LAMBDA_UNDER = 2.00

# Weak-league lambda adjustments (OU specific)
WEAK_ROI_OVER_LAMBDA_BOOST = 0.30
WEAK_ROI_UNDER_LAMBDA_REDUCTION = 0.20

# Worst-ROI leagues for Over 2.5 (all-time, >=10 settled). These picks still
# qualify, but the board flags them so the danger is visible — same idea as the
# O0.5TG side-aware flag. English lower-league/cup afternoons dominate the leak.
OU_DANGER_ROI_OVER_LEAGUES = (
    "fa trophy", "football league one", "football league championship",
    "ryman premier",
)

# OU H2H rates
OU_H2H_MAX_LOOKBACK = 6
OU_H2H_MIN_MEETINGS = 3
OU_H2H_OVER_BLOCK_RATE = 0.33
OU_H2H_UNDER_BLOCK_RATE = 0.67

# Recent-form veto (2026-12-08): fade an extreme recent away-side goal leak.
# Over 2.5 picks where the away team conceded >= this many goals across its
# last 6 AWAY (venue) games hit 71.1% vs a 64.7% base-kept set (~42% volume
# cost). Extreme venue leakiness mean-reverts, and those games are the ones
# that come up short of three goals.
OVER_AWAY_VENUE_GA_VETO = 12

# Home draw-heavy veto (2026-12-08): fade Over 2.5 when the HOME side has drawn
# its way through the recent stretch. A run of draws is the signature of tight,
# low-separating games where the 2.5 line rarely clears. Picks where the home
# team DREW >= OVER_HOME_DRAW_VETO_DRAWS of its last OVER_HOME_DRAW_WINDOW
# all-venue games hit 40.5% over the full history (breakeven 51.3%) and were
# P&L-negative; the vetoed group sat below the kept rate in BOTH date halves.
# Needs OVER_HOME_DRAW_MIN_GAMES in-window so a short sample cannot trip it.
OVER_HOME_DRAW_WINDOW = 5
OVER_HOME_DRAW_VETO_DRAWS = 3
OVER_HOME_DRAW_MIN_GAMES = 4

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
# Tiers are driven by the MODEL PROBABILITY, not the blended confidence score.
# The old composite cutoffs never separated outcomes (perfect 66.7% ≈ close
# 67.2%) because every qualifying pick already clears the same gates. The model
# probability is a monotonic function of the strength gap and IS calibrated
# (Home Win wins ~67% against an average implied prob of ~67%), so tiering on it
# makes Premium a genuinely stronger favourite and orders the tiers by outcome.
HW_TIER_PREMIUM_PROB = 0.72   # clear favourite: strength gap ≳ 0.25
HW_TIER_SOLID_PROB = 0.66     # the gate floor (gap 0.16) lands at ~65.5%
# Draws are 52% of all Home Win losses. The engine already vetoes the obvious
# draw traps, so the remaining lever is to demand a CLEARER favourite: a wider
# strength gap and a higher model probability. Both are AND'd in
# hw_model_gate_passes, so raising either shrinks the board toward the games a
# favourite is likeliest to actually win.
HW_MIN_MODEL_PROB = 0.58
HW_MIN_STRENGTH_GAP = 0.16
HW_HALFLIFE = 3.0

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
# Home Win cup veto (2026-12-08). Pooling every settled pick across all four
# markets and splitting by competition type + confidence surfaced one weakness
# that is both large and split-half stable: cup ties in the Home Win market.
# Cup picks settle at 50.0% (15W-15L) overall and just 35.0% (7W-13L) in the
# close tier, against 69.1% for the same close tier in leagues — a gap that
# holds in both date-halves (H1 38.5%, H2 28.6%). Cup venue form is thin and
# cross-competition, so a lower/part-time home side hosting a stronger league
# side is read as a normal home edge. Cups are only weak at the close tier
# (Solid+ cup picks held up 8W-2L), so the veto fires only when the model prob
# is in the close band (< HW_TIER_SOLID_PROB). Over 2.5 is the opposite (better
# in cups) and BTTS Yes already has its own cup veto, so this is
# Home-Win-specific rather than a global cup exclusion.
HW_CUP_VETO_KEYWORDS = (
    "cup", "copa", "trophy", "coupe", "pokal", "beker",
    "taca", "trofeo", "challenge", "shield",
)
HW_REGRESSION_WIN_STREAK = 5
HW_REGRESSION_PENALTY = 0.08
HW_H2H_MIN_MEETINGS = 2
HW_H2H_MAX_LOOKBACK = 6
HW_H2H_AWAY_WIN_RATIO = 2.0
HW_H2H_MIN_AWAY_WINS_FOR_ADVANTAGE = 2

# Away road-attack VOLUME veto (2026-12-08). Every other Home Win veto that
# touches the away side is count/streak/rate based (away unbeaten >= 4 of 6,
# away scored in >= 3 of 6, away won >= 2 of last 3 away, away clean sheets).
# None of them weigh how MANY the away side actually scores on the road, so a
# side that scores 2-3 a game away but loses as often as it wins slips through.
# Veto Home Win when the away team's total goals across its last up to
# HW_AWAY_ROAD_ATTACK_WINDOW away games reaches HW_AWAY_ROAD_ATTACK_GF, with a
# full HW_AWAY_ROAD_ATTACK_MIN_GAMES sample required. Replaying the settled
# board: 66.9% -> 71.9% on the full history (vetoes 36.6%), and 73.6% -> 80.4%
# on the post-recent-form base (vetoes 34.5%); monotonic in the threshold and
# split-half stable. In-sample (n=320) — treat as a direction, not a figure.
HW_AWAY_ROAD_ATTACK_WINDOW = 10
HW_AWAY_ROAD_ATTACK_GF = 10
HW_AWAY_ROAD_ATTACK_MIN_GAMES = 6

# =============================================================================
# BTTS (Both Teams To Score)
# =============================================================================
MAX_BTTS_YES_SCORE = 14
MAX_BTTS_NO_SCORE = 14
# (BTTS_MIN_6 / NON_BTTS_MIN_6 already defined in OU section above)

# BTTS No is the one market with a structurally losing record (all-time
# ~15-17, ~47%, and no confidence tier above 50%). Raise-bar attempts did not
# find a profitable slice, so stop publishing/recording it until it proves
# positive. Flip to True to revive it.
BTTS_PUBLISH_NO = False

MIN_COMBINED_LAMBDA_BTTS_YES = 2.50
MAX_COMBINED_LAMBDA_BTTS_NO = 2.80
PREMIUM_COMBINED_LAMBDA_BTTS_YES = 2.90
PREMIUM_COMBINED_LAMBDA_BTTS_NO = 2.20

DEFAULT_ODDS_BTTS_YES = 1.90
DEFAULT_ODDS_BTTS_NO = 1.85

# over25tips.com official BTTS point algorithm
MIN_O25TIPS_BTTS_YES_POINTS = 7.0
MAX_O25TIPS_BTTS_NO_POINTS = 3.0
O25TIPS_FORM_WINDOW = 6

BTTS_WEIGHT_RULES = 0.40
BTTS_WEIGHT_MODEL = 0.40
BTTS_WEIGHT_EDGE = 0.20
BTTS_TIER_PREMIUM_CUTOFF = 0.62
BTTS_TIER_SOLID_CUTOFF = 0.54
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

# Recent-form veto (2026-12-08, RE-TUNED 2026-12-08 for PROFIT): fade a strong
# (winning-form) away side. BTTS Yes picks where the away team WON >= this many
# of its last 6 OVERALL games. Winning away sides tend to control games / win to
# nil, so it is the HOME goal that goes missing and the both-teams-score leg
# fails. Retuned 3 -> 4 under the profit lens: at >=4 the vetoed cohort is
# 44.1% (breakeven 52.6%) and P&L-negative, while the picks the old >=3 cut was
# also deleting sat at/above breakeven and were profit-accretive. The home-side
# BTTS Yes axes (_home_poor_form_btts_veto) were removed in the same retune —
# they were at/above breakeven and only deleted profit.
BTTS_AWAY_OVERALL_WINS_VETO = 4

# Away-defence veto (2026-12-08): the mirror image of the veto above. BTTS Yes
# needs BOTH sides to score, so a defensively solid away side is the failure
# signal — it can shut the home side out and break the both-score leg. BTTS Yes
# picks where the away team kept >= 3 clean sheets in its last 10 OVERALL games
# won only 50.0% versus a 65.5% base-kept rate (n=14 vetoed; stable in both
# date-halves). Modest volume cost (~24% of the post-existing-veto set).
BTTS_AWAY_CLEAN_SHEETS_VETO = 3
BTTS_AWAY_CLEAN_SHEETS_MIN = 10

# BTTS No combined-blanking veto (2026-12-08). BTTS No is the engine's weakest
# published market (46.9% on 32 settled picks, no profitable tier). Rebuilding the
# settled picks showed the losses cluster in ONE regime: games where the two
# sides had recently been on a blanking run — i.e. exactly the low-scoring form
# the No model leans on. Those recency reads mean-revert, so the model's most
# "confident-looking" No picks were its worst. The veto fires when the two sides'
# combined failed-to-score count over their last BTTS_NO_BLANK_WINDOW overall
# games reaches BTTS_NO_BLANK_VETO, and it is SYMMETRIC (home and away each show
# the effect) and not driven by a few repeat teams (19 distinct away teams across
# the 20 vetoed picks). 46.9% -> 81.8% (keeps 11/32), stable in both date-halves.
# Both sides need BTTS_NO_BLANK_MIN_GAMES in-window so a short sample cannot trip
# it. HONEST CAVEAT: this rests on 32 settled picks — direction, not precision.
BTTS_NO_BLANK_WINDOW = 10
BTTS_NO_BLANK_VETO = 7
BTTS_NO_BLANK_MIN_GAMES = 5

# BTTS No away-side confirmation (2026-12-08 follow-up). The combined-blank veto
# above fires on the two sides' SUMMED blanking run; requiring the AWAY side to
# own most of it tightens the fade to the higher-conviction cases. Veto only when
# combined blanks >= BTTS_NO_BLANK_VETO AND the away side itself blanked >= this
# many of its last BTTS_NO_BLANK_WINDOW overall games. On the 32 settled No picks
# this lifts the kept rate 81.8% -> 85.7% AND the kept P&L +5.65u -> +8.20u while
# keeping MORE volume (11 -> 14 picks); the vetoed group sits at 16.7% and is
# below the kept rate in BOTH date halves. HONEST CAVEAT: still a 32-pick sample.
BTTS_NO_AWAY_BLANK_VETO = 4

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
OO05_VENUE_STREAK_6 = (5, 6)
OO05_VENUE_STREAK_5 = (4, 5)

# Defence gates (opponent conceding) — HARD VETO
OO05_OPP_VENUE_LEAK_5 = (4, 5)
OO05_OPP_OVERALL_LEAK_10 = (8, 10)
OO05_OPP_VENUE_ELITE_5 = (5, 5)
OO05_OPP_OVERALL_ELITE_10 = (10, 10)

# Opponent venue-defence veto (2026-12-08): the defence gate above is COUNT
# based (did the opponent concede in 4/5 venue or 8/10 overall); it never weighs
# HOW MANY the opponent ships. A side can concede in most games yet still be
# stingy — that leakage severity is the missing axis. This veto adds it using
# the opponent's cumulative goals-conceded over its last 6 games AT THE
# RELEVANT VENUE (away side's away record; home side's home record).
#
# RE-TUNED 2026-12-08 for PROFIT, not win rate. The first cut (home 11, away 9)
# lifted win rate but a full-history P&L replay showed it removed ~1,650 O0.5TG
# picks that were still worth ~+243u at the engine's 1.45/1.55 prices — i.e. it
# deleted profit, because those odds imply a low 69.0% / 64.5% breakeven and the
# discarded picks sat well above it. The veto now only fires on cohorts whose
# win rate falls TO the breakeven or below: Home-to-Score opp conceded <= 5 in
# last 6 away (cohort ~69%, breakeven 69%), keeping ~96% of volume and nudging
# ROI 17.0%->17.6%; Away-to-Score opp conceded <= 3 in last 6 home (cohort
# ~57%, breakeven 64.5%), which is all but inert — the away market is already
# strongly profitable and should not be filtered.
OO05_OPP_VENUE_GA6_VETO_HOME = 5    # Home-to-Score: veto only when away side conceded <= 5 in last 6 away
OO05_OPP_VENUE_GA6_VETO_AWAY = 3    # Away-to-Score: veto only when home side conceded <= 3 in last 6 home
OO05_OPP_VENUE_GA6_MIN = 6          # opponent must have 6 venue games for the sum to be meaningful

OO05_WEAK_ROI_KEYWORDS = (
    "youth", "u17", "u19", "u20", "u21", "amateur", "friendly",
    "pre-season", "copa do brasil sub", "qualification preliminary",
    "women reserve", "reserve", "academy", "trial", "exhibition",
)
OO05_WEAK_ROI_MULTIPLIER = 0.85

# Away teams are blanked materially more often than home teams on this market
# (all-time O0.5TG: home 81% vs away 77%). The engine applies identical
# qualifiers to both sides, so this raises the away side's rule-count bar by
# one to close the systematic gap.
OO05_AWAY_MIN_SCORE_BONUS = 1

# Worst-ROI leagues for O0.5TG, split by side (>=15 settled, realistic 1.45/1.55
# odds). Picks here still qualify, but the board marks them so the danger is
# visible. Home and away leak in DIFFERENT leagues, so they are listed apart:
# home blanks most in Romanian Liga 1 / Spanish La Liga / Mexican Primera;
# away blanks most in Chile Primera / Italian Serie A / Spanish Segunda / FA Cup.
OO05_DANGER_ROI_HOME_LEAGUES = (
    "romanian liga 1", "spanish la liga", "mexican primera",
)
OO05_DANGER_ROI_AWAY_LEAGUES = (
    "romanian liga 1", "chile primera", "italian serie a",
    "spanish segunda", "english fa cup",
)

OO05_WEIGHT_RULES = 0.45
OO05_WEIGHT_MODEL = 0.35
OO05_WEIGHT_EDGE = 0.20

OO05_TIER_PREMIUM_CUTOFF = 0.65
OO05_TIER_SOLID_CUTOFF = 0.55

# =============================================================================
# Live odds + value (edge) gate  (see odds.py)
# =============================================================================
# Every engine picks on model probability alone; nothing checked the PRICE. An
# 82%-probability pick is still a losing bet when the market prices it at 1.12
# (implied 89%). This gate supplies the missing half: real per-fixture decimal
# odds from API-Football, and each engine only publishes a pick when its model
# probability clears the market's implied probability by ODDS_MIN_EDGE_PCT.
#
# Source is API-Football (v3.football.api-sports.io), the same provider already
# billed for match results in fetch_results.py. Requires API_FOOTBALL_KEY in the
# environment; without it every fixture has "no odds" and, under ODDS_REQUIRE,
# nothing is published (strict — a pick with no price cannot be a value bet).
ODDS_ENABLED = True
ODDS_REQUIRE = True            # True: no odds -> not published (strict value mode)
ODDS_MIN_EDGE_PCT = 3.0        # model prob must beat implied prob by >= 3 pct pts
ODDS_API_URL = "https://v3.football.api-sports.io"
ODDS_CACHE_DIR = ".odds_cache"
ODDS_BOOKMAKER_AGG = "mean"    # "mean" | "max" — per-market across bookmakers
ODDS_MIN_TEAM_MATCH = 0.86     # difflib ratio floor for same-club name matching
ODDS_REQUEST_TIMEOUT = 20

# Soccerbase -> API-Football name aliases for clubs the normaliser cannot
# reconcile automatically. Keys are the Soccerbase name, values the API name.
ODDS_TEAM_ALIASES = {
    "Dag & Red": "Dagenham & Redbridge",
    "West Brom": "West Bromwich Albion",
    "Man City": "Manchester City",
    "Man United": "Manchester United",
    "Man Utd": "Manchester United",
    "Nott'm Forest": "Nottingham Forest",
    "Sheff Wed": "Sheffield Wednesday",
    "Sheff United": "Sheffield United",
    "Sheff Utd": "Sheffield United",
}
