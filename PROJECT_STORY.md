# The `over-under` Story

*A story about a small, self-running soccer-prediction system — how it makes picks,
how it keeps itself honest, and what it has learned about the leagues that betray it.*

---

## 1. What this is

`over-under` is an automated soccer-tipping system built for one purpose: publish a
short, curated board of high-confidence picks to Telegram (a free channel and a VIP
channel) every day, then **prove** — with real settled results — whether those picks
were worth anything.

It is not a model that just shouts predictions. Its defining idea is the opposite:
*every pick is judged afterwards*, and any league or market that quietly stops
working gets blocked, demoted to the shadows, or flagged until it earns its way back.

The board covers five market families:

| Market | Meaning |
|---|---|
| **Over 2.5** | 3 or more goals in the match |
| **Under 2.5** | 2 or fewer goals |
| **Home Win** | the home side wins |
| **BTTS Yes / No** | both teams score / at least one is kept out |
| **Over 0.5 Team Goal (OO05)** | the home (or away) side scores at least once |

Picks are stored as confidence tiers, which are shown to readers as:

`perfect → Premium 🔥`  ·  `qualified → Solid ✅`  ·  `close → Watchlist 👀`

---

## 2. How a pick is born

Each morning the system walks a fixture list and pushes every candidate through a
funnel:

1. **Scrape** — data comes from Soccerbase, cached in a shared SQLite database
   (`soccerbase_cache.db`) so nothing is fetched twice ([scraping.py](scraping.py)).
2. **Model** — the four engines turn the raw form into a number and a tier.
3. **Filter** — a pick must clear the static blocklist ([blacklist.json](blacklist.json)),
   the head-to-head "bogey" vetoes, and the rolling auto-block gates.
4. **Publish** — surviving picks are written to `prediction_history.json` with
   `published: true` and rendered into the Telegram board.
5. **Settle** — once games finish, results are fetched and written back; the pick
   becomes a `win`, `loss`, or `push`.
6. **Learn** — those settled results feed straight back into the auto-block gates
   for tomorrow.

That final arrow — results feeding back into selection — is the whole point. The
system is a loop, not a one-way broadcast.

---

## 3. Chapter One — the engines

Four engines, one per market family, each with its own philosophy:

- [over25_soccerbase.py](over25_soccerbase.py) — Poisson goal model with a
  Dixon-Coles correction for low-scoring correlation.
- [home_win_soccerbase.py](home_win_soccerbase.py) — a rule system plus H2H vetoes
  and Kelly-based stake sizing.
- [btts_soccerbase.py](btts_soccerbase.py) — independent, asymmetric thresholds for
  the Yes and No sides.
- [oo05_soccerbase.py](oo05_soccerbase.py) — "will this team score at least once",
  the highest-volume market by far.

Across all of them sits a shared multi-factor weighting (roughly **0.40 rules /
0.40 model / 0.20 edge**) and a data penalty that punishes thin samples, so a
confident-looking pick built on two matches doesn't get mistaken for a real signal.

---

## 4. Chapter Two — keeping score

[prediction_tracker.py](prediction_tracker.py) is the memory of the system and its
accountant. It owns `prediction_history.json`, the single source of truth, and
computes rolling per-league, per-market statistics.

Two guardrails came out of this chapter:

**The two-tier league filter.** A pick from a *static* block (region / integrity, via
`blacklist.json`) is skipped entirely. A pick from a *statistical* block is still
processed and settled, but stored as a **shadow entry** (`published: false`) — it
never appears in public reports, yet its result still counts toward the stats. That
way a struggling league keeps building evidence and can un-block itself when it
improves.

**The auto-block gates** (rolling 120-day window, per league-market):

| Bucket | Blocked when |
|---|---|
| General poor league | ≥ 10 decided **and** win-rate < 50% |
| Low-sample league | ≥ 3 decided **and** win-rate < 35% |
| Weak-ROI region | blocked unless ≥ 2 decided **and** win-rate ≥ 60% |

The weak-ROI list encodes hard-won knowledge: Ireland, Allsvenskan, Superettan,
Belarus, K-League, Mexican Primera, Brazilian Serie A, MLS, Ecuador, Argentina,
Chile. These are places where even the *safest* picks historically leak.

`is_blocked_league(league, market)` is the authoritative "is this league below the
bar on this market?" decision — and it's the same rule the audit leans on later.

---

## 5. Chapter Three — the outside opinion

A model grading its own homework is dangerous. So [site_crosscheck.py](site_crosscheck.py)
pulls three independent tippers — **Forebet**, **Statarea** and **TotalCorner** —
and compares them against our board, pick by pick.

- **Over 2.5** agrees when Statarea is > 70%.
- **Under 2.5** agrees when Statarea is ≤ 40%.
- **Home Win** agrees when **either** Forebet **or** Statarea is ≥ 55% (a union rule).
- **Home / Away to Score** agrees when TotalCorner's goal streaks line up.

Each row shows a per-source emoji — ✅ at/above the line, 🟠 below it, ❔ missing — so
a pick that *looks* agreed can be seen for what it is when one source is actually
soft on it. Every pick that both our board and the sites agree on is written to
`crosscheck_agreed.json`: the **agreed cohort**, the picks meant to be safest of all.

The cross-check is **advisory and flag-only**. It never changes a pick, a result, or
a history file. It only speaks — and on Telegram it speaks *only* about agreement,
so the daily digest stays decluttered.

---

## 6. Chapter Four — watching for betrayal

When a league keeps failing despite everything lining up, that's not bad luck — it's
a league that *betrays logic*. A scheduled task (`OverUnder-CrosscheckAudit-9am-EAT`,
daily at 09:20 EAT) runs [crosscheck_audit.py](crosscheck_audit.py) to hunt exactly
that.

By default it grades the **agreed cohort** — the picks that were supposed to be
bulletproof — and raises 🔴 if their hit-rate in any league-market falls below the
bar. A clean day stays silent; the tool only pings when something is wrong.

Then it grew a wider lens. `--all-leagues` scans **every** league in the history,
not just the agreed cohort, and reports three failure modes side by side:

- **A. Below-bar win rate** — a league under-performing on one specific market,
  flagged with the very rule `prediction_tracker` blocks on.
- **B. Strong-pick losses** — a league that loses even our `perfect`-tier picks.
- **C. Teams that don't deliver** — not leagues, but *teams*. When our pick leans on
  one team (the home side expected to win, or the side expected to score) and that
  team keeps failing, it surfaces here — because the rot is sometimes in the club,
  not the competition.

A flag is only as trustworthy as its sample, so the rules demand volume: a team must
show up at least 4 times and win under half, or have burned at least 2 perfect-tier
picks, before it's named. (An early version flagged eight teams that were all 1–2 at
n=3 — pure noise. The floor exists because of them.)

---

## 7. Chapter Five — going back in time

The newest chapter is a memory of the past: a **match-level back-test**. `--failures`
replays the entire history and lists every single match where our pick leaned on a
team that then let us down — the date, the league, the fixture, **who we expected to
deliver**, the confidence tier, and the final score.

```
2026-12-03  Brazilian Serie A   Flamengo vs Chapecoense   Flamengo to win   perfect   0-0
2026-12-02  Premier League      Bournemouth vs Brighton     Bournemouth to win  close   0-0
```

`--all-time` removes the 120-day window; `--team NAME` zooms onto one club. It turns
"we lose sometimes" into "here are the exact matches, row by row".

One honest limit: `prediction_history.json` begins on **2026-09-09**. The rolling
120-day window already covers essentially the whole life of the project, so the
back-test can't reach further back — there simply isn't older data yet. Every
tomorrow adds more.

---

## 8. What the system has learned

The audit didn't just build a tool; it produced findings, and they've hardened into
memory:

- **Brazilian Serie A is the great logic-betrayer** — it under-performs on Over,
  Home Win, BTTS-Yes *and* BTTS-No, and burns perfect picks on Home-to-Score.
- **Mexico (Primera Apertura), MLS, Japanese J1 and Chile Primera** are confirmed
  weak spots specifically for our *high-confidence* picks.
- **English Championship** reliably under-delivers on Over 2.5 and Away-to-Score
  relative to how confident we are — the exact "why didn't you warn me?" that
  started this whole audit line of work.
- **Win rate is a seductive but misleading metric.** OO05 posts glittering win rates
  yet a comparatively modest ROI — the two numbers tell different stories.

These lessons live in `project_memory.md` so they outlast any single session.

**The December tuning pass.** A series of changes came out of an honest look at what
was leaking, driven by one losing day across every market:

1. **BTTS No was cut.** It was the *only* market with a structurally losing record
   (all-time ~15-17, ~47%, and no confidence tier above 50%). Raise-bar attempts
   never found a profitable slice, so `BTTS_PUBLISH_NO = False` (config.py) removes
   it from the boards and the tracked picks in one place. It can be revived by
   flipping the flag once it proves positive.
2. **The Over λ gate eased 3.10 → 2.95** to claw back volume culled by the earlier
   3.10 tightening, while staying above the 2.75 that was too loose. Premium Over
   stays strict at 3.30, so the top tier is untouched.
3. **A two-legged Over rule** (over25tips H1+A1, `_both_teams_hot_goal_form`) lets
   an Over through when *both* the home side (last 3 at home) and the away side
   (last 3 away) have scored 7+ goals, even if the rule count fell short — but the
   λ gate and every safety veto still apply, so it adds volume without loosening
   the net.
4. **Team-scoring (O0.5TG) — both sides leak, in different leagues.** Every one of
   the 572 settled losses is the picked team getting blanked, and the away side
   blanks materially more often than home (all-time 77% vs 81%). Two fixes:
   - The engine now requires an away pick to clear one extra rule pass
     (`OO05_AWAY_MIN_SCORE_BONUS` in config.py).
   - The *worst-ROI leagues* are no longer hidden. They are **side-aware**, because
     home and away blank in different places: home worst in Romanian Liga 1 /
     Spanish La Liga / Mexican Primera; away worst in Romanian Liga 1 / Chile
     Primera / Italian Serie A / Spanish Segunda / FA Cup. The board tags those
     picks `⚠ ROI-risk league` (`OO05_DANGER_ROI_HOME_LEAGUES` /
     `OO05_DANGER_ROI_AWAY_LEAGUES`, applied by `_is_danger_roi_league(league, side)`).
   The market's ceiling is ~82% (its own perfect tier), so 100% is not a target — the
   aim is to close the away gap and make the danger visible on whichever side it sits.
5. **Reading every market's losses at once.** A cross-market pass over the settled
   losses showed one common setback: the **tight, low-event, evenly-matched game**.
   Every Over loss is a ≤2-goal match (100% of them); 52% of Home Win losses are
   *draws*; BTTS Yes and O0.5TG both lose to a clean sheet / blank. Two market-level
   fixes followed:
   - **Home Win — demand a clearer favourite.** Draws are half its losses, and its
     own draw-avoidance vetoes were not cutting deep enough, so `HW_MIN_STRENGTH_GAP`
     rose 0.12 → 0.16 and `HW_MIN_MODEL_PROB` 0.55 → 0.58 (AND'd in
     `hw_model_gate_passes`). Note the tiers never separated here (perfect 66.7% vs
     close 66.4%) — the ranking, not just the bar, is the open issue.
   - **Over — flag the leak leagues.** FA Trophy, Football League One, Championship
     and Ryman Premier bleed the Over market (down to −24%) but were unflagged, so
     they now carry the `⚠ ROI-risk league` marker on the board
     (`OU_DANGER_ROI_OVER_LEAGUES`, applied by `_is_danger_roi_over_league`).
6. **Home Win tiers reworked, and an acca shortlist added.** Two follow-ups once the
   goal shifted to *more wins on accumulators*:
   - **Home Win tiers now order by outcome.** The blended confidence score never
     separated them (perfect 66.7% ≈ close 67.2%), so tiers are computed from the
     model probability instead — a monotonic function of the strength gap that is
     itself calibrated (Home Win wins ~67% against an implied ~67%).
     `HW_TIER_PREMIUM_PROB = 0.72` / `HW_TIER_SOLID_PROB = 0.66` replace the old
     composite cutoffs; the tier now comes from `hw_tier_from_prob`.
   - **A daily "🏦 ACCA BANKERS" shortlist** (`build_banker_section` in
     build_telegram_daily.py) ranks the day's legs by our own *settled* hit-rate per
     market/side/tier and lists only the few at ≥ 74% — in practice the team-to-score
     legs (home 81%, away 76–83%), the one market reliable enough to anchor
     accumulators. It is advisory: it never adds, drops, or changes a pick. The
     cross-check "agreed" cohort was checked first and is *not* uniformly better
     (Home Win 50% n16, Over 44% n9); only agreed **Away to Score** stands out
     (23-1, 95.8% n24).

7. **A loss retrospective → five market-specific recent-form vetoes (aggressive
   band).** The history stores only the final score and confidence, so this pass
   *rebuilt* every pick's pre-match form from the Soccerbase cache (99.97% of 3090
   settled picks were reconstructable) and looked for what the losers had in common
   — the user's own hunch (home side failing to win recently, or blanking, or a
   strong road form on the away side). The sharpest shared marker was **home-side
   recent form**, plus **away-side road resilience**. The first cut was deliberately
   *conservative* (each veto dropped ≤~26% of volume), but it proved too shallow, so
   the band was widened to **aggressive (≤~55% drop)** and each market got a *veto
   built for its own market* rather than a copy of the Home Win shape:
   - **Home Win** (`_home_recent_form_veto`) — veto if the home side LOST ≥ 2 of its
     last 6 overall **OR** the away side was UNBEATEN in ≥ 4 of its last 6.
     66.9% → **76.4%** (−54% volume).
   - **Home to Score** (`_home_scoring_form_veto`) — veto if the home side WON ≤ 2 of
     its last 6 overall **OR** the away side lost ≤ 1 of its last 6 away games.
     80.9% → **87.2%** (−58% volume).
   - **Away to Score** (`_away_scoring_form_veto`, *new*) — the away-side mirror:
     veto if the away side was BLANKED in ≥ 2 of its last 6 away games **OR** lost
     ≥ 3 of its last 6 away games. 76.8% → **79.7%** (−53% volume). This market had
     no veto at all before.
   - **Over 2.5** (`_home_low_scoring_over_veto`) — veto if the home side scored in
     ≤ 3 of its last 6 overall **OR** the away side WON ≥ 3 of its last 6.
     64.1% → **66.7%** (−53% volume). Over has a low ceiling: even aggressive cuts
     only reach ~67%.
   - **BTTS Yes** (`_home_poor_form_btts_veto`, *retired 2026-12-08 — see item 12*) —
     veto if the home side WON ≤ 2 of its last 6 overall **OR** was blanked in ≥ 2 of
     its last 6 home games. 59.5% → **65.0%** (−52% volume).
   **Follow-up — 2026-12-08 (Over 2.5 + BTTS Yes, re-scanned).** A second pass on
   exactly the two markets the user flagged reused the same cache-rebuild method —
   form reconstructed as-of each pick's date across all 763 settled Over-2.5 /
   BTTS-Yes picks — and swept every form field for a veto that lifts the
   post-Dec-7 board (no rule from the published over25tips/BTTS sites moved it, so
   the lift had to come from the losses). Two more single-axis vetoes shipped:
   - **Over 2.5** (`_away_extreme_leak_over_veto`) — veto if the away side conceded
     ≥ 12 goals across its last 6 away games. 64.7% → **71.1%** on the retained base
     (−42% of it). Extreme venue leakiness mean-reverts; those are the games that
     stall below three goals.
   - **BTTS Yes** (`_away_hot_form_btts_veto`) — veto if the away side WON ≥ 3 of its
     last 6 overall. 60.9% → **73.5%** on the retained base (−51% of it). A winning
     away side tends to control games / win to nil, so the *home* goal is the one
     that goes missing.
   Both were chosen because they also held across a date-split (first-half vs
   second-half picks), preferred over higher-lift but unstable cuts.
   **Honest caveat.** The rules were chosen *on the same settled data they are scored
   on*, so the live lift will be smaller than the figures above, and BTTS is
   small-sample (n~126). A genuine finding from the pass: the **BTTS "market-native"
   cut** (vetoing when either side was blank-prone at its venue) did **nothing** —
   ~24% of volume dropped for a flat win-rate — so BTTS's lift only exists by folding
   in home overall form. The 90% the user is chasing is only reachable at very small
   volume; the honest targets are ~78% Home Win / ~85% Home to Score / ~81% Away to
   Score, and the measured backtests above sit just under those.

8. **A cross-market common-weakness scan → the close band of cup fixtures cut
   from Home Win.** Rather than re-tuning one market, this pass *pooled every
   settled pick across all four markets* and split by competition type and
   confidence, hunting for a weakness that recurs everywhere. One stood out as both
   large and **split-half stable**: **cup ties in the Home Win market.** Cup picks
   settle at **50.0% (15W-15L)** and, in the close tier specifically, at **35.0%
   (7W-13L)** against 69.1% for the same close tier in leagues — a gap that holds in
   both date-halves (H1 38.5%, H2 28.6%). The failure shape is the classic cup
   upset: a lower/part-time **home** side hosting a stronger league side
   (Stenh'semuir vs Hearts, Hornchurch vs Blackpool, Stafford vs Grimsby) is read as
   an ordinary home edge because cup venue form is thin and cross-competition.
   Because cups are only weak *at the close tier* — cup picks that clear the Solid
   threshold held up at 8W-2L — the cut is band-limited rather than a blanket ban.
   Every other market also behaves differently in cups (Over 2.5 is actually
   *better*, +9.2pt; BTTS Yes already carries `_cup_mismatch_veto`), so this is
   Home-Win-specific. A new single-axis veto (`_cup_competition_veto`, keywords in
   `HW_CUP_VETO_KEYWORDS`) blocks Home Win in cup competitions **when the model
   prob is in the close band (`< HW_TIER_SOLID_PROB`)**: **66.9% → 69.0%** (−20
   picks, −6.3% of Home Win volume), with zero false positives on league names. It
   is a smaller lift than the recent-form vetoes, but it removes a whole *category*
   of loss without discarding the cup picks that were working.

9. **Chasing 90% on O0.5TG → the opponent's leakage SEVERITY was the missing
   axis (and one requested filter that did NOT replicate).** A third pass drove the
   two team-goal markets from the reconstructed 4,087-pick feature set. The
   structural gap was clear once the funnel was replayed in code: every shipped
   O0.5TG gate is **COUNT** based — the streak gate counts games the team scored in,
   the defence gate counts games the opponent conceded in (≥ 4/5 venue or 8/10
   overall). None of them weigh *how many* the opponent actually ships, so a side
   that concedes exactly one most weeks passes the gate while still being a stingy,
   hard-to-score-against defence. One new single-axis veto closes it
   (`_opponent_venue_solidity_veto`): veto Home/Away-to-Score when the **opponent's
   cumulative goals conceded over its last 6 games at the relevant venue** is low.
   - **Home to Score** — away side conceded ≤ 11 across its last 6 away games:
     84.9% → **88.3%** (keeps 49%). Threshold is the looser of the two because home
     sides score more, so a moderately-solid visiting defence is still beatable.
   - **Away to Score** — home side conceded ≤ 9 across its last 6 home games:
     79.4% → **81.2%** (keeps 49%). Tighter cut: the away market is the more fragile
     side.
   Both are split-half stable (home vetoed-half H1 82.6 / H2 80.7; away H1 75.5 /
   H2 80.3), and a full 6-game opponent sample is required so a two-game blip cannot
   trip them.
   - **BTTS Yes** (`_away_defensive_solidity_btts_veto`) — the requested
     away-defence filter: veto when the away side kept ≥ 3 clean sheets in its last
     10 overall games. 65.5% → **70.5%** (keeps 76%), stable in both halves
     (vetoed-half 42.9% / 57.1%). Small sample (n=14 vetoed) — treated as a
     direction, not a precise figure.
   - **Over 2.5 — the requested away-output filter did NOT replicate, so it was NOT
     shipped.** Both candidate cuts (away blanked ≥ 2 of last 6; away scored ≤ 3 of
     last 5) looked strong in the pooled sweep (+5pt) but their vetoed group was
     *above* the kept rate in the first date-half (H1 82.6% / H2 62.0% for the
     blank cut) — a one-half artefact that would have removed winners. Over also has
     a low ceiling and only ~27% of the post-existing-veto base survives, so no
     extra cut was worth it.
   **Honest caveat.** As before, every threshold was chosen *on the same settled
   data it is scored on*, so the live lift will be smaller; the BTTS cut rests on a
   small n. The 90%+ the user asked about is only reachable at ~15% of volume
   (oo05/home ≈93%, oo05/away ≈91%) — the moderate keep-≈50% band documented here is
   the deliberate compromise.

10. **BTTS No was net-losing — until you stop trusting its recent-form premise.**
    BTTS No had been left off-limits because it settled at only **46.9%** (n=32) — a
    loss-making market. Replaying its 32 settled picks against the reconstructed
    feature set showed *where* it loses: the losses cluster in games where **both**
    sides had lately been on a blanking run. That is exactly the low-scoring
    recency the No model over-trusts, and — like the oo05 story above — that recency
    **mean-reverts**: two teams that just stopped scoring are not reliably about to
    keep it up. The fix is a single symmetric veto
    (`_combined_blanking_run_btts_no_veto`): block No when the two sides' **combined
    failed-to-score count over their last 10 overall games reaches 7** (both sides
    need ≥ 5 games in-window so a short sample cannot trip it). **46.9% → 81.8%**
    (keeps 11/32; the vetoed 21/32 won only 28.6%). Split-half stable (vetoed-half
    H1 18.2 / H2 40.0). Before shipping it I ruled out the obvious artefacts: the
    signal is **symmetric** (home-side and away-side blank counts both separate on
    their own), **not team-clustered** (19 distinct away teams across the 20 vetoed
    picks), survives **within-month** (Sep: vetoed 0% vs kept 83%; Nov: 27% vs 80%),
    and behaves **consistently in the mirror population** (in BTTS Yes, away blank
    ≥ 4 lifts Yes to 83% and drops No to 25%). **Honest caveat:** this is the
    smallest sample of any shipped veto (n=32, 21 vetoed) and tuned on the same data
    it is scored on, so treat 81.8% as a direction, not a number.
    **Follow-up (2026-12-08, profit re-tune — see item 12).** The user still found
    BTTS No's rate too low. Requiring the **away side to own the blanking run**
    (away blanked ≥ 4 of its last 10, on top of the combined sum ≥ 7) lifts the kept
    rate to **85.7%** *and* the kept P&L +5.65u → **+8.20u** while keeping *more*
    picks (11 → 14); the vetoed group sits at 16.7% and stays below the kept rate in
    both date-halves. Config `BTTS_NO_AWAY_BLANK_VETO = 4`.

11. **Home Win — the away side's road-attack VOLUME was the last uncovered axis.**
    Home Win already carried ten-plus vetoes, but every one that touched the
    away team was **count/streak/rate** based — "away unbeaten ≥ 4 of 6", "away
    scored in ≥ 3 of 6", "away won ≥ 2 of last 3 away", "away clean sheets".
    None weight *how many* the away side scores on the road, so a team that
    scores 2–3 a game away yet loses as often as it wins slips through every
    gate and turns a "safe" home pick into a shootout (the same
    count-vs-severity gap the O0.5TG opponent veto closed). Reading the 39
    losses that survive the recent-form veto, the dominant residual pattern is
    exactly that. One new single-axis veto
    (`_away_road_attack_volume_veto`): block Home Win when the away team's
    **total goals across its last up to 10 away games reaches 10**, a full
    6-game sample required. Replaying the settled board: **66.9% → 71.9%** on
    the full history (vetoes 36.6%), and **73.6% → 80.4%** on the
    post-recent-form base (vetoes 34.5%). The signal is **monotonic in the
    threshold** (each notch tighter lowers the vetoed win rate) and
    **split-half stable**. **Honest caveat:** in-sample on n=320, and it
    overlaps the recent-form veto on ~56% of the picks it removes — the mean
    "away is a live threat" is real, but the exact lift is optimistic.

12. **Profit re-tune (2026-12-08): replaying the shipped vetoes showed three of them
    were deleting *profit*, not losses.** A counterfactual replayed every campaign
    form-veto over the full settled history (`tempfile/counterfactual.py`; flat 1u at
    the engine's DEFAULT odds, excluding the strength/H2H/prob-gated cuts that were
    already applied at publish time). It exposed a systematic error: the vetoes were
    built to raise **win rate**, but the default odds set very different breakevens —
    Home Win 2.80 → 35.7%, Over 2.5 1.95 → 51.3%, oo05 home 1.45 → **69.0%**, oo05
    away 1.55 → **64.5%**. Where the breakeven is low (oo05) a pick can be a "loser"
    on the win-rate lens and still be strongly +EV, so vetoing it *removed money*.
    Under the user's **profit-optimised** objective (veto only sub-breakeven cohorts;
    keep volume) four changes shipped:
    - **O0.5TG re-tune** (`OO05_OPP_VENUE_GA6_VETO_HOME` 11→5, `…_AWAY` 9→3). The old
      cuts deleted ~+243u of *still-profitable* picks; the retuned cuts keep
      **+281.4u / +243.6u** (home/away) instead of +152.1u / +129.3u, and the volume
      cost falls −57.6%→**−3.7%** and −53.4%→**−0.5%**.
    - **Over 2.5 new veto** (`_home_draw_heavy_over_veto`): veto when the **home side
      DREW ≥ 3 of its last 5 all-venue games**. That cohort hit 40.5% (breakeven
      51.3%) and was P&L-negative; stable in both date-halves. 62.5% → **64.1%**,
      ROI 24.3 → **27.3%**, volume −6.6%.
    - **BTTS Yes retuned to away-only axes** (`BTTS_AWAY_OVERALL_WINS_VETO` 3→4;
      `_home_poor_form_btts_veto` removed). The home-side axes sat at/above breakeven
      and only deleted profit; only the away-side cuts are profit-accretive.
      59.1% → **68.1%**, and P&L **+21.3u** (vs +10.6u at the old cut) at a volume
      cost of −86.6%→**−45.7%**.
    - **BTTS No away-side confirmation** (`BTTS_NO_AWAY_BLANK_VETO = 4`; see item
      10's follow-up): **85.7%** and +8.20u while keeping *more* picks.
    - **Under 2.5 / Home Win — deliberately unchanged.** Under 2.5 has only 6 settled
      picks (nothing usable). Home Win: a profit scan found *no* cohort below its
      35.7% breakeven — the weakest candidate still cleared it (42.9%) — i.e. every HW
      veto deletes profit — but the user chose to **keep** the HW win-rate vetoes, so
      they stand. Net book total: **73.5% → 75.5%**, P&L +969.7u → +837.4u at −10.1%
      volume (vs −49.2% volume / +572.8u under the pre-retune vetoes).
    **Honest caveat.** Same in-sample caveat as above — thresholds chosen on the data
    they are scored on. The oo05 figures rest on large n (1657/1306), but the BTTS No
    confirmation is still a 32-pick sample: direction, not precision.

13. **Back-testing the "100% category" → the Banker (A+) tier (2026-12-08).** The user
    asked whether a stricter filter could push wins toward certainty, and for a way to
    surface it. A 60/40 date-split search over the reconstructed feature set
    (`tempfile/hundo2.py`, ranked by `min(train_wr, test_wr)`) found **no literal 100%**
    filter — but five **pure-form, prediction-time** rules that lift wins *and* hold
    out-of-sample:
    - **Home Win** — home unbeaten over its last 5 overall: 78.2% (n110; 78%/78%).
    - **Over 2.5** — away ≥ 2.8 goals/game over its last 6 away: 82.1% (n39; 82%/82%).
    - **BTTS Yes** — home ≥ 2.6 goals/game over its last 5 home: 75.0% (n36; 81%/60%).
    - **O0.5 Home** — away blanked in each of its last 3 away: **93.5%** (n46; 93%/94%).
    - **O0.5 Away** — away won ≥ 8 of its last 10 overall: **88.1%** (n67; 86%/90%).
    Combined the cohort settles at **82.9% vs 73.7% baseline** (~7% of volume, stable
    83%/82% across halves) and carries **+215.30u** of the book's +974.35u. It is
    surfaced as **`Banker` 🏅** without touching any report: each engine drops a small
    form **sidecar** (`banker_picks_<market>_<date>.json`, [banker.py](banker.py)) that
    [curate_picks.py](curate_picks.py) reads to promote matching accepted picks and to
    print a dedicated **BANKER (A+)** section (the O0.5 markets, which the curation
    pipeline doesn't parse, still list there straight from the sidecar). **Honesty
    caveat:** ~83% is not 100%; BTTS Yes is the weakest / least stable (n36, 81%→60%
    split) and is documented as a direction, not a promise. VIP reports and Telegram
    are untouched.

The lesson repeated here: when a market has no profitable tier, *cut it* rather than
keep re-tuning it; when you want more volume, *widen the value gate*, not the vetoes;
when a market cannot be made perfect, *re-tighten the weak side and label the weak
leagues*; and when several markets leak at once, *look for the one shared match type
they all lose to* rather than treating each in isolation.



---

## 9. The map

| Area | Files |
|---|---|
| **Engines** | `home_win_soccerbase.py`, `over25_soccerbase.py`, `btts_soccerbase.py`, `oo05_soccerbase.py` |
| **Scrape + config** | `scraping.py`, `config.py`, `utils.py`, `team_data_manager.py` |
| **Tracking + blocks** | `prediction_tracker.py`, `blacklist.json`, `prediction_history.json` |
| **Results** | `fetch_results.py`, `update_results.py`, `update_manual_results.py`, `manual_results.csv` |
| **Cross-check** | `site_crosscheck.py`, `statarea_compare.py`, `crosscheck_agreed.json` |
| **Audit / back-test** | `crosscheck_audit.py` |
| **Delivery** | `build_telegram_daily.py`, `send_daily_telegram.py`, `send_results_telegram.py`, `send_periodic_telegram.py` |
| **Reports** | `generate_weekly_report.py`, `generate_monthly_report.py`, `consolidate_reports.py`, `reports_history.md` |
| **Automation** | `.github/workflows/run_daily.yml`, `run_local.bat` |
| **Tests** | `test_regressions.py` |

---

## 10. How it runs itself

Two independent schedulers keep the loop turning:

- **GitHub Actions** ([run_daily.yml](.github/workflows/run_daily.yml)) runs five
  jobs: publish the committed board to Telegram (04:00 EAT), cross-check it against
  the outside sites (09:00 EAT), settle results (10:00 EAT), and build the weekly
  (Mondays) and monthly (1st) reports.
- **Local Windows tasks** handle the time-sensitive pieces GitHub's scheduler is too
  blunt for: `OverUnder-Crosscheck-9am-EAT` and `OverUnder-CrosscheckAudit-9am-EAT`.

A human still runs `run_local.bat` to generate and commit each day's board; the CI
then delivers it. Credentials (bot token, chat IDs, API keys) live only in `.env`
locally and in GitHub Secrets in the cloud — never in the repository.

---

## 11. Where the story stands

The system now does three things well: it **predicts**, it **keeps score honestly**,
and it **tells on itself** when a league or a team stops deserving trust. The
cross-check adds an outside opinion; the audit turns results into early warning; the
back-test turns history into evidence.

Every new settled match is another page. The point was never to be right all the
time — it was to know, precisely and without ego, *where* we're wrong, and to stop
publishing the things that don't work.
