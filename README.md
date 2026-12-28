# Soccer Prediction System
Automated daily soccer predictions with performance tracking for monetization.

## Features
- 🏠 Home win predictions with rule system, H2H bogey detection, and Kelly staking
- 🔥 Over/Under 2.5 goals predictions with Poisson modeling and Dixon-Coles correction
- 🎯 BTTS (Both Teams To Score) Yes / No predictions
- 🧠 Head-to-Head (H2H) vetoes across all three markets to catch opponent-specific bogeys missed by general form
- 🚦 League filtering:
  - **Club blocks** (Home Win) via `blacklist.json` — — clubs excluded from Home Win picks only
  - **Statistical blocks** (weak ROI, poor win-rate) — tracked as `published=false` so ROI data builds and they auto-unblock when improving
- 📊 Automatic performance tracking with win/loss history and rolling auto-block statistics
- 📈 Monthly/weekly performance reports
- 💌 Daily email alerts
- 📱 Telegram notifications (Free and VIP channels)
- 📋 Auto-populated `manual_results.csv` (all recorded fixtures, including shadow picks, await scores)
- 💰 Affiliate-friendly design for monetization

## Quick Start

### 1. Daily Predictions (Automated)
Runs automatically every morning via GitHub Actions.

### Run locally and post to Telegram

`run_local.bat` fetches results, generates all four markets (Over/Under,
BTTS, Home Win, and Over 0.5 Team Goal), builds the Telegram report, and posts
it automatically when the following values are in a local `.env` file. Copy
`.env.example` to `.env` and fill in the values:

```powershell
TELEGRAM_BOT_TOKEN=your-bot-token
TELEGRAM_CHAT_ID=@your_free_channel
TELEGRAM_VIP_CHAT_ID=-1001234567890
```

```powershell
.\run_local.bat
```

Use a numeric channel ID (normally beginning with `-100`) for a private VIP
channel; an invite link cannot receive bot messages. Add the bot as a channel
administrator with permission to post. The credentials are intentionally read
from environment variables and are never stored in this repository.

### 2. Updating Results
After matches finish, update results using the automated fetcher:

```bash
python fetch_results.py
```

This will try multiple data sources in order to get match results:
1. Football-Data.org (primary, free tier covers Chile, Argentina, World Cup)
2. API-Football (fallback)
3. Manual override (CSV/JSON)

You can also use manual entry directly:
```bash
python update_results.py
```

### 3. Auto-populate manual entry sheet
Predictions are auto-added to `manual_results.csv` each time a predictor runs, including shadow picks from statistically-blocked leagues. To back-fill history entries into the CSV:

```bash
python update_manual_results.py
```

### 4. Manual Results Entry
If APIs don't cover your matches, add results directly to `manual_results.csv` (columns: `date,home_team,away_team,score`):

```csv
date,home_team,away_team,score
2026-06-15,Team A,Team B,2-1
```

Or create `manual_results.json` with structure:
  ```json
  {
    "results": [
      {
        "date": "2026-06-15",
        "home_team": "Team A",
        "away_team": "Team B",
        "score": "2-1"
      }
    ]
  }
  ```

You can also edit `prediction_history.json` directly.
Change `"result": "pending"` to:
- `"win"` if prediction was correct
- `"loss"` if prediction was incorrect
- `"push"` for draws or exact 2 goals

## Data Sources

### API Keys (Optional but Recommended)
Set these environment variables in GitHub Secrets for better reliability:

- `FOOTBALL_DATA_KEY`: Get free from https://www.football-data.org/client/register
- `API_FOOTBALL_KEY`: Get from https://www.api-football.com/

## File Structure

| File | Description |
|------|-------------|
| home_win_soccerbase.py | Home win prediction engine (rules + H2H vetoes + Kelly) |
| over25_soccerbase.py | Over/Under 2.5 goals prediction engine (Poisson + Dixon-Coles) |
| btts_soccerbase.py | BTTS Yes / No prediction engine |
| prediction_tracker.py | History tracking system, auto-block stats, report builders, `record_predictions()` with `published` flag |
| fetch_results.py | Automated result fetcher with multiple data sources |
| update_results.py | User-friendly result updater |
| update_manual_results.py | Auto-populate `manual_results.csv` from `prediction_history.json` |
| generate_monthly_report.py | Monthly performance report generator |
| generate_weekly_report.py | Weekly performance report generator |
| blacklist.json | Home Win club blocklists (football `blocked_home_win_teams` & basketball `blocked_basketball_home_win_teams`) |
| prediction_history.json | Full history store: home_win / over_under / btts picks with `result`, `final_score`, and `published: false` for shadow (stat-blocked) picks |
| manual_results.csv | Auto-populated CSV - add `score` values for leagues not covered by free APIs |
| .github/workflows/run_daily.yml | GitHub Actions workflow |

## Monetization Ideas
1. **Affiliate Marketing**: Promote bookmaker affiliate links in your reports
2. **Freemium Model**: Offer free daily picks and detailed VIP picks with stake recommendations
3. **Sponsored Posts**: Work directly with bookmakers once you have an audience
4. **Subscription Service**: Charge monthly for access to your VIP channel

## Notes
- This is for educational purposes only
- Gambling has risks, gamble responsibly
- Never bet more than you can afford to lose

## System Architecture

### League Filtering & Club Blocks
Leagues are evaluated across two independent filter layers. Region/league blocking has been retired, so a fixture is skipped only when its club is on the Home Win blocklist.

| Layer | Source | Effect |
|-------|--------|--------|
| **Club block (Home Win)** | `blacklist.json` → `blocked_home_win_teams` / `blocked_basketball_home_win_teams` | Club excluded from Home Win picks only. Football and basketball lists are kept separate. |
| **Statistical auto-block** | Rolling 120-day win-rate from `prediction_history.json` | Pick is **processed and recorded** with `"published": false` (a "shadow entry"). Result is counted toward future ROI stats so the league can auto-unblock. Never appears in user-facing reports. |

### `published` Flag Lifecycle
Each entry in `prediction_history.json` stores `"published": true | false`:
- **`published: true`** → Pick appears in Telegram / email reports and yesterday results summaries.
- **`published: false`** → Tracked for ROI calculations only. Invisible in public reports. Never inflates the visible record.

### Data-Driven Feedback Loop
The auto-unblock cycle runs as follows (code in `prediction_tracker.py`):

1. **Predict phase**: Each predictor skips only the Home Win club blocks. Qualifying picks from statistically-blocked leagues are collected normally.
2. **Record phase**: `record_predictions()` calls `is_statistical_block_only()` → sets `"published": false` for statistical-only blocks.
3. **Result phase**: Results are populated via APIs or `manual_results.csv` regardless of `published` flag.
4. **Stats phase**: `_compute_poor_league_tables()` reads ALL settled picks (no `published` filter) to compute per-market bucket win-rates.
5. **Auto-block gates**:
   - General poor leagues: `≥10 decided` with win-rate `<50%` → blocked (or low-sample: `≥3 decided` with win-rate `<35%`)
   - Weak-ROI buckets (Allsvenskan, Ireland, K-League, MLS, etc.): blocked until `≥2 decided` AND win-rate `≥60%`
6. **Repeat**: Once a weak league hits the allow-threshold, new picks automatically flow through as `published: true`.

### H2H Veto Rules
Applied across all three markets. H2H is capped at 6 most-recent meetings between the specific pair.

| Market | Threshold | Rule |
|--------|-----------|------|
| Home Win | ≥2 meetings home vs away | Veto if away wins ≥ 2 **AND** away wins ≥ 2.0 × max(1, home wins) |
| Over 2.5 | ≥3 H2H meetings | Veto Over if ≤33% went Over 2.5 |
| Under 2.5 | ≥3 H2H meetings | Veto Under if ≥67% went Over 2.5 |
| BTTS Yes / No | ≥3 H2H meetings | Symmetric 33% / 67% veto on each side |

### Goal Market Gate Proportional Fallback (Thin Data)
New seasons often have fewer than 6 venue form matches. All gates fall back proportionally:
- 6 matches full data → standard thresholds (e.g. 3/6 Over, 3/6 BTTS)
- <6 available → scale to ≥50–67% of available (capped at minimum 2 matches to pass)
- Min form `len` guards are relaxed at season start to maximize fixture volume.

## 📊 Weekly Performance Report

Regenerate fresh reports at any time (reads live from `prediction_history.json`):

```bash
python generate_weekly_report.py
python generate_monthly_report.py
```

**Last Snapshot:** 2026-08-03 06:29

### Over 2.5 Goals

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W30 | 54 | 28 | 26 | 51.9% |
| 2026-W29 | 41 | 27 | 14 | 65.9% |
| 2026-W28 | 13 | 9 | 4 | 69.2% |
| 2026-W27 | 10 | 4 | 6 | 40.0% |
| 2026-W26 | 23 | 13 | 10 | 56.5% |
| 2026-W25 | 8 | 6 | 2 | 75.0% |

### Home Win

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W30 | 18 | 13 | 5 | 72.2% |
| 2026-W29 | 20 | 12 | 8 | 60.0% |
| 2026-W28 | 6 | 4 | 2 | 66.7% |
| 2026-W27 | 4 | 2 | 2 | 50.0% |
| 2026-W26 | 10 | 6 | 4 | 60.0% |
| 2026-W25 | 3 | 3 | 0 | 100.0% |

### BTTS (Yes + No)

Pending — data builds as `btts_soccerbase.py` runs. Generate fresh tables via `generate_weekly_report.py` once settled picks accumulate.











## Weekly Performance Report

**Last Updated:** 2026-12-28 10:46

### Over 2.5 Goals

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W51 | 43 | 27 | 14 | 62.8% |
| 2026-W50 | 254 | 152 | 102 | 59.8% |
| 2026-W49 | 84 | 59 | 25 | 70.2% |
| 2026-W48 | 89 | 52 | 34 | 58.4% |
| 2026-W47 | 110 | 74 | 32 | 67.3% |
| 2026-W46 | 80 | 49 | 25 | 61.3% |

### Under 2.5 Goals

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W51 | 2 | 0 | 2 | 0.0% |
| 2026-W50 | 16 | 7 | 9 | 43.8% |
| 2026-W48 | 1 | 1 | 0 | 100.0% |
| 2026-W46 | 1 | 0 | 1 | 0.0% |
| 2026-W36 | 4 | 2 | 2 | 50.0% |

### Home Win

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W51 | 51 | 30 | 21 | 58.8% |
| 2026-W50 | 187 | 108 | 79 | 57.8% |
| 2026-W49 | 52 | 29 | 23 | 55.8% |
| 2026-W48 | 53 | 30 | 22 | 56.6% |
| 2026-W47 | 69 | 41 | 26 | 59.4% |
| 2026-W46 | 56 | 42 | 13 | 75.0% |

### BTTS Yes

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W51 | 14 | 6 | 8 | 42.9% |
| 2026-W50 | 57 | 36 | 21 | 63.2% |
| 2026-W49 | 14 | 12 | 2 | 85.7% |
| 2026-W48 | 18 | 10 | 7 | 55.6% |
| 2026-W47 | 25 | 14 | 10 | 56.0% |
| 2026-W46 | 17 | 8 | 9 | 47.1% |

### BTTS No

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W51 | 32 | 23 | 9 | 71.9% |
| 2026-W50 | 62 | 35 | 27 | 56.5% |
| 2026-W49 | 2 | 1 | 0 | 50.0% |
| 2026-W48 | 3 | 3 | 0 | 100.0% |
| 2026-W47 | 4 | 1 | 3 | 25.0% |
| 2026-W46 | 6 | 3 | 3 | 50.0% |

### Over 0.5 Team Goal

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W51 | 351 | 287 | 57 | 81.8% |
| 2026-W50 | 968 | 767 | 200 | 79.2% |
| 2026-W49 | 463 | 367 | 91 | 79.3% |
| 2026-W48 | 558 | 432 | 107 | 77.4% |
| 2026-W47 | 650 | 510 | 123 | 78.5% |
| 2026-W46 | 502 | 385 | 102 | 76.7% |


**Last Updated:** 2026-12-21 09:59

### Over 2.5 Goals

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W50 | 254 | 152 | 102 | 59.8% |
| 2026-W49 | 84 | 59 | 25 | 70.2% |
| 2026-W48 | 89 | 52 | 34 | 58.4% |
| 2026-W47 | 110 | 74 | 32 | 67.3% |
| 2026-W46 | 80 | 49 | 25 | 61.3% |
| 2026-W45 | 37 | 23 | 13 | 62.2% |

### Under 2.5 Goals

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W50 | 16 | 7 | 9 | 43.8% |
| 2026-W48 | 1 | 1 | 0 | 100.0% |
| 2026-W46 | 1 | 0 | 1 | 0.0% |
| 2026-W36 | 4 | 2 | 2 | 50.0% |

### Home Win

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W50 | 186 | 108 | 78 | 58.1% |
| 2026-W49 | 52 | 29 | 23 | 55.8% |
| 2026-W48 | 53 | 30 | 22 | 56.6% |
| 2026-W47 | 69 | 41 | 26 | 59.4% |
| 2026-W46 | 56 | 42 | 13 | 75.0% |
| 2026-W45 | 22 | 11 | 10 | 50.0% |

### BTTS Yes

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W50 | 57 | 36 | 21 | 63.2% |
| 2026-W49 | 14 | 12 | 2 | 85.7% |
| 2026-W48 | 18 | 10 | 7 | 55.6% |
| 2026-W47 | 25 | 14 | 10 | 56.0% |
| 2026-W46 | 17 | 8 | 9 | 47.1% |
| 2026-W45 | 6 | 5 | 1 | 83.3% |

### BTTS No

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W50 | 62 | 35 | 27 | 56.5% |
| 2026-W49 | 1 | 1 | 0 | 100.0% |
| 2026-W48 | 3 | 3 | 0 | 100.0% |
| 2026-W47 | 4 | 1 | 3 | 25.0% |
| 2026-W46 | 6 | 3 | 3 | 50.0% |
| 2026-W45 | 2 | 2 | 0 | 100.0% |

### Over 0.5 Team Goal

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W50 | 967 | 767 | 199 | 79.3% |
| 2026-W49 | 459 | 367 | 91 | 80.0% |
| 2026-W48 | 558 | 432 | 107 | 77.4% |
| 2026-W47 | 650 | 510 | 123 | 78.5% |
| 2026-W46 | 502 | 385 | 102 | 76.7% |
| 2026-W45 | 192 | 140 | 42 | 72.9% |


**Last Updated:** 2026-12-14 18:23

### Over 2.5 Goals

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W49 | 84 | 59 | 25 | 70.2% |
| 2026-W48 | 87 | 52 | 34 | 59.8% |
| 2026-W47 | 110 | 74 | 32 | 67.3% |
| 2026-W46 | 80 | 49 | 25 | 61.3% |
| 2026-W45 | 37 | 23 | 13 | 62.2% |
| 2026-W44 | 137 | 84 | 52 | 61.3% |

### Under 2.5 Goals

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W48 | 1 | 1 | 0 | 100.0% |
| 2026-W46 | 1 | 0 | 1 | 0.0% |
| 2026-W36 | 4 | 2 | 2 | 50.0% |

### Home Win

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W49 | 50 | 28 | 22 | 56.0% |
| 2026-W48 | 52 | 30 | 22 | 57.7% |
| 2026-W47 | 69 | 41 | 26 | 59.4% |
| 2026-W46 | 56 | 42 | 13 | 75.0% |
| 2026-W45 | 22 | 11 | 10 | 50.0% |
| 2026-W44 | 55 | 40 | 15 | 72.7% |

### BTTS Yes

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W49 | 14 | 12 | 2 | 85.7% |
| 2026-W48 | 17 | 10 | 7 | 58.8% |
| 2026-W47 | 25 | 14 | 10 | 56.0% |
| 2026-W46 | 17 | 8 | 9 | 47.1% |
| 2026-W45 | 6 | 5 | 1 | 83.3% |
| 2026-W44 | 29 | 15 | 14 | 51.7% |

### BTTS No

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W49 | 1 | 1 | 0 | 100.0% |
| 2026-W48 | 3 | 3 | 0 | 100.0% |
| 2026-W47 | 4 | 1 | 3 | 25.0% |
| 2026-W46 | 6 | 3 | 3 | 50.0% |
| 2026-W45 | 2 | 2 | 0 | 100.0% |
| 2026-W44 | 4 | 1 | 3 | 25.0% |

### Over 0.5 Team Goal

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W49 | 459 | 367 | 91 | 80.0% |
| 2026-W48 | 543 | 432 | 107 | 79.6% |
| 2026-W47 | 650 | 510 | 123 | 78.5% |
| 2026-W46 | 502 | 385 | 102 | 76.7% |
| 2026-W45 | 192 | 140 | 42 | 72.9% |
| 2026-W44 | 695 | 531 | 155 | 76.4% |


**Last Updated:** 2026-12-07 12:33

### Over 2.5 Goals

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W48 | 87 | 52 | 34 | 59.8% |
| 2026-W47 | 110 | 74 | 32 | 67.3% |
| 2026-W46 | 80 | 49 | 25 | 61.3% |
| 2026-W45 | 37 | 23 | 13 | 62.2% |
| 2026-W44 | 137 | 84 | 52 | 61.3% |
| 2026-W43 | 29 | 19 | 10 | 65.5% |

### Under 2.5 Goals

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W48 | 1 | 1 | 0 | 100.0% |
| 2026-W46 | 1 | 0 | 1 | 0.0% |
| 2026-W36 | 4 | 2 | 2 | 50.0% |

### Home Win

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W48 | 52 | 30 | 22 | 57.7% |
| 2026-W47 | 69 | 41 | 26 | 59.4% |
| 2026-W46 | 56 | 42 | 13 | 75.0% |
| 2026-W45 | 22 | 11 | 10 | 50.0% |
| 2026-W44 | 55 | 40 | 15 | 72.7% |
| 2026-W43 | 22 | 21 | 1 | 95.5% |

### BTTS Yes

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W48 | 17 | 10 | 7 | 58.8% |
| 2026-W47 | 25 | 14 | 10 | 56.0% |
| 2026-W46 | 17 | 8 | 9 | 47.1% |
| 2026-W45 | 6 | 5 | 1 | 83.3% |
| 2026-W44 | 29 | 15 | 14 | 51.7% |
| 2026-W43 | 8 | 7 | 1 | 87.5% |

### BTTS No

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W48 | 3 | 3 | 0 | 100.0% |
| 2026-W47 | 4 | 1 | 3 | 25.0% |
| 2026-W46 | 6 | 3 | 3 | 50.0% |
| 2026-W45 | 2 | 2 | 0 | 100.0% |
| 2026-W44 | 4 | 1 | 3 | 25.0% |
| 2026-W37 | 3 | 1 | 2 | 33.3% |

### Over 0.5 Team Goal

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W48 | 540 | 431 | 105 | 79.8% |
| 2026-W47 | 644 | 510 | 123 | 79.2% |
| 2026-W46 | 502 | 385 | 102 | 76.7% |
| 2026-W45 | 192 | 140 | 42 | 72.9% |
| 2026-W44 | 695 | 531 | 155 | 76.4% |
| 2026-W43 | 128 | 104 | 24 | 81.2% |


**Last Updated:** 2026-11-30 12:50

### Over 2.5 Goals

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W47 | 110 | 74 | 32 | 67.3% |
| 2026-W46 | 80 | 49 | 25 | 61.3% |
| 2026-W45 | 37 | 23 | 13 | 62.2% |
| 2026-W44 | 137 | 84 | 52 | 61.3% |
| 2026-W43 | 29 | 19 | 10 | 65.5% |
| 2026-W37 | 39 | 26 | 12 | 66.7% |

### Under 2.5 Goals

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W46 | 1 | 0 | 1 | 0.0% |
| 2026-W36 | 4 | 2 | 2 | 50.0% |

### Home Win

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W47 | 69 | 41 | 26 | 59.4% |
| 2026-W46 | 56 | 42 | 13 | 75.0% |
| 2026-W45 | 22 | 11 | 10 | 50.0% |
| 2026-W44 | 55 | 40 | 15 | 72.7% |
| 2026-W43 | 22 | 21 | 1 | 95.5% |
| 2026-W37 | 21 | 12 | 9 | 57.1% |

### BTTS Yes

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W47 | 25 | 14 | 10 | 56.0% |
| 2026-W46 | 17 | 8 | 9 | 47.1% |
| 2026-W45 | 6 | 5 | 1 | 83.3% |
| 2026-W44 | 29 | 15 | 14 | 51.7% |
| 2026-W43 | 8 | 7 | 1 | 87.5% |
| 2026-W37 | 4 | 2 | 2 | 50.0% |

### BTTS No

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W47 | 4 | 1 | 3 | 25.0% |
| 2026-W46 | 6 | 3 | 3 | 50.0% |
| 2026-W45 | 2 | 2 | 0 | 100.0% |
| 2026-W44 | 4 | 1 | 3 | 25.0% |
| 2026-W37 | 3 | 1 | 2 | 33.3% |
| 2026-W36 | 10 | 4 | 6 | 40.0% |

### Over 0.5 Team Goal

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W47 | 642 | 508 | 123 | 79.1% |
| 2026-W46 | 501 | 385 | 102 | 76.8% |
| 2026-W45 | 192 | 140 | 42 | 72.9% |
| 2026-W44 | 695 | 531 | 155 | 76.4% |
| 2026-W43 | 128 | 104 | 24 | 81.2% |
| 2026-W37 | 78 | 62 | 16 | 79.5% |


**Last Updated:** 2026-11-23 11:40

### Over 2.5 Goals

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W46 | 80 | 49 | 25 | 61.3% |
| 2026-W45 | 37 | 23 | 13 | 62.2% |
| 2026-W44 | 137 | 84 | 52 | 61.3% |
| 2026-W43 | 29 | 19 | 10 | 65.5% |
| 2026-W37 | 39 | 26 | 12 | 66.7% |
| 2026-W36 | 116 | 70 | 45 | 60.3% |

### Under 2.5 Goals

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W46 | 1 | 0 | 1 | 0.0% |
| 2026-W36 | 4 | 2 | 2 | 50.0% |

### Home Win

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W46 | 56 | 42 | 13 | 75.0% |
| 2026-W45 | 22 | 11 | 10 | 50.0% |
| 2026-W44 | 55 | 40 | 15 | 72.7% |
| 2026-W43 | 22 | 21 | 1 | 95.5% |
| 2026-W37 | 21 | 12 | 9 | 57.1% |
| 2026-W36 | 27 | 17 | 10 | 63.0% |

### BTTS Yes

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W46 | 17 | 8 | 9 | 47.1% |
| 2026-W45 | 6 | 5 | 1 | 83.3% |
| 2026-W44 | 29 | 15 | 14 | 51.7% |
| 2026-W43 | 8 | 7 | 1 | 87.5% |
| 2026-W37 | 4 | 2 | 2 | 50.0% |
| 2026-W36 | 21 | 14 | 7 | 66.7% |

### BTTS No

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W46 | 6 | 3 | 3 | 50.0% |
| 2026-W45 | 2 | 2 | 0 | 100.0% |
| 2026-W44 | 4 | 1 | 3 | 25.0% |
| 2026-W37 | 3 | 1 | 2 | 33.3% |
| 2026-W36 | 10 | 4 | 6 | 40.0% |

### Over 0.5 Team Goal

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W46 | 501 | 385 | 102 | 76.8% |
| 2026-W45 | 192 | 140 | 42 | 72.9% |
| 2026-W44 | 695 | 531 | 155 | 76.4% |
| 2026-W43 | 128 | 104 | 24 | 81.2% |
| 2026-W37 | 78 | 62 | 16 | 79.5% |
| 2026-W36 | 168 | 126 | 37 | 75.0% |


**Last Updated:** 2026-11-16 10:32

### Over 2.5 Goals

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W45 | 36 | 23 | 13 | 63.9% |
| 2026-W44 | 137 | 84 | 52 | 61.3% |
| 2026-W43 | 29 | 19 | 10 | 65.5% |
| 2026-W37 | 39 | 26 | 12 | 66.7% |
| 2026-W36 | 116 | 70 | 45 | 60.3% |

### Under 2.5 Goals

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W36 | 4 | 2 | 2 | 50.0% |

### Home Win

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W45 | 21 | 11 | 10 | 52.4% |
| 2026-W44 | 55 | 40 | 15 | 72.7% |
| 2026-W43 | 22 | 21 | 1 | 95.5% |
| 2026-W37 | 21 | 12 | 9 | 57.1% |
| 2026-W36 | 27 | 17 | 10 | 63.0% |

### BTTS Yes

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W45 | 6 | 5 | 1 | 83.3% |
| 2026-W44 | 29 | 15 | 14 | 51.7% |
| 2026-W43 | 8 | 7 | 1 | 87.5% |
| 2026-W37 | 4 | 2 | 2 | 50.0% |
| 2026-W36 | 21 | 14 | 7 | 66.7% |

### BTTS No

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W45 | 2 | 2 | 0 | 100.0% |
| 2026-W44 | 4 | 1 | 3 | 25.0% |
| 2026-W37 | 3 | 1 | 2 | 33.3% |
| 2026-W36 | 10 | 4 | 6 | 40.0% |

### Over 0.5 Team Goal

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W45 | 182 | 140 | 42 | 76.9% |
| 2026-W44 | 695 | 531 | 155 | 76.4% |
| 2026-W43 | 128 | 104 | 24 | 81.2% |
| 2026-W37 | 78 | 62 | 16 | 79.5% |
| 2026-W36 | 168 | 126 | 37 | 75.0% |


**Last Updated:** 2026-11-09 10:53

### Over 2.5 Goals

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|

### Under 2.5 Goals

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|

### Home Win

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|

### BTTS Yes

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|

### BTTS No

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|

### Over 0.5 Team Goal

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|


**Last Updated:** 2026-11-03 09:48

### Over 2.5 Goals

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W44 | 14 | 9 | 5 | 64.3% |
| 2026-W43 | 29 | 19 | 10 | 65.5% |
| 2026-W37 | 39 | 26 | 12 | 66.7% |
| 2026-W36 | 116 | 70 | 45 | 60.3% |

### Under 2.5 Goals

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W36 | 4 | 2 | 2 | 50.0% |

### Home Win

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W44 | 2 | 2 | 0 | 100.0% |
| 2026-W43 | 22 | 21 | 1 | 95.5% |
| 2026-W37 | 21 | 12 | 9 | 57.1% |
| 2026-W36 | 27 | 17 | 10 | 63.0% |

### BTTS Yes

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W44 | 4 | 2 | 2 | 50.0% |
| 2026-W43 | 8 | 7 | 1 | 87.5% |
| 2026-W37 | 4 | 2 | 2 | 50.0% |
| 2026-W36 | 21 | 14 | 7 | 66.7% |

### BTTS No

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W37 | 3 | 1 | 2 | 33.3% |
| 2026-W36 | 10 | 4 | 6 | 40.0% |

### Over 0.5 Team Goal

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W44 | 47 | 36 | 11 | 76.6% |
| 2026-W43 | 128 | 104 | 24 | 81.2% |
| 2026-W37 | 78 | 62 | 16 | 79.5% |
| 2026-W36 | 168 | 126 | 37 | 75.0% |


**Last Updated:** 2026-11-02 10:37

### Over 2.5 Goals

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W43 | 29 | 19 | 10 | 65.5% |
| 2026-W37 | 39 | 26 | 12 | 66.7% |
| 2026-W36 | 116 | 70 | 45 | 60.3% |

### Under 2.5 Goals

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W36 | 4 | 2 | 2 | 50.0% |

### Home Win

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W43 | 22 | 21 | 1 | 95.5% |
| 2026-W37 | 21 | 12 | 9 | 57.1% |
| 2026-W36 | 27 | 17 | 10 | 63.0% |

### BTTS Yes

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W43 | 8 | 7 | 1 | 87.5% |
| 2026-W37 | 4 | 2 | 2 | 50.0% |
| 2026-W36 | 21 | 14 | 7 | 66.7% |

### BTTS No

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W37 | 3 | 1 | 2 | 33.3% |
| 2026-W36 | 10 | 4 | 6 | 40.0% |

### Over 0.5 Team Goal

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W43 | 128 | 104 | 24 | 81.2% |
| 2026-W37 | 78 | 62 | 16 | 79.5% |
| 2026-W36 | 168 | 126 | 37 | 75.0% |


**Last Updated:** 2026-11-01 22:23

### Over 2.5 Goals

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W37 | 38 | 26 | 12 | 68.4% |
| 2026-W36 | 116 | 70 | 45 | 60.3% |

### Under 2.5 Goals

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W36 | 4 | 2 | 2 | 50.0% |

### Home Win

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W43 | 5 | 5 | 0 | 100.0% |
| 2026-W37 | 21 | 12 | 9 | 57.1% |
| 2026-W36 | 27 | 17 | 10 | 63.0% |

### BTTS Yes

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W37 | 4 | 2 | 2 | 50.0% |
| 2026-W36 | 21 | 14 | 7 | 66.7% |

### BTTS No

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W37 | 3 | 1 | 2 | 33.3% |
| 2026-W36 | 10 | 4 | 6 | 40.0% |

### Over 0.5 Team Goal

| Week | Matches | Wins | Losses | Win Rate |
|------|---------|------|--------|----------|
| 2026-W37 | 78 | 62 | 16 | 79.5% |
| 2026-W36 | 163 | 126 | 37 | 77.3% |
