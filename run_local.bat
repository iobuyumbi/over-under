@echo off
setlocal
cd /d "%~dp0"

REM Force Python into UTF-8 mode so emoji/box-drawing output cannot crash with
REM "UnicodeEncodeError: 'charmap' codec can't encode ..." on a Windows console
REM whose default code page is cp1252. Applies to every python call below.
set "PYTHONUTF8=1"

REM Prefer the project's local virtualenv so `python` resolves to an interpreter
REM that actually has requirements.txt installed. Falls back to whatever
REM `python` is on PATH when no .venv exists.
if exist ".venv\Scripts\python.exe" set "PATH=%CD%\.venv\Scripts;%PATH%"

REM ============================================================
REM  Soccer Picks -- local launcher
REM
REM  Just double-click this file and pick a numbered option.
REM
REM  Power users can skip the menu by passing arguments:
REM    run_local.bat [YYYY-MM-DD] [--no-send] [--no-push]
REM      --no-send  build the board but let CI deliver it to Telegram
REM      --no-push  build everything but do not commit or push
REM
REM  Menu option [11] "Predict ahead" asks for a number of days and publishes
REM  one board covering the next N days (today included). The board then adds a
REM  Date column. It applies to that run only.
REM ============================================================

REM ---- Run date: first non-flag argument, else today ----
REM A date passed explicitly is pinned for the whole session. An auto-computed
REM date is remembered as non-explicit so :refresh_date can recompute it, which
REM matters if the launcher sits open across midnight.
set "RUN_DATE_EXPLICIT="
set "RUN_DATE=%~1"
if "%RUN_DATE:~0,1%"=="-" set "RUN_DATE="
if defined RUN_DATE (
  set "RUN_DATE_EXPLICIT=1"
) else (
  for /f %%I in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd"') do set "RUN_DATE=%%I"
)

REM ---- Optional flags, any of the first three positions ----
set "SKIP_SEND="
set "SKIP_PUSH="
if /i "%~1"=="--no-send" set "SKIP_SEND=1"
if /i "%~2"=="--no-send" set "SKIP_SEND=1"
if /i "%~3"=="--no-send" set "SKIP_SEND=1"
if /i "%~1"=="--no-push" set "SKIP_PUSH=1"
if /i "%~2"=="--no-push" set "SKIP_PUSH=1"
if /i "%~3"=="--no-push" set "SKIP_PUSH=1"

REM ---- Publish window: how many consecutive days the four engines publish ----
REM 1 = today only (default). Menu option [11] sets it for one run so several
REM upcoming days land on one board (the board then shows a Date column).
set "PUBLISH_DAYS=1"

REM ---- Load variables from .env (gitignored) into this cmd session ----
REM Only sets a VAR if that VAR is not already defined in the environment,
REM so explicit set-on-the-shell overrides win. Skips blank lines and
REM lines starting with '#'. Values are read verbatim after the first '='.
if exist .env (
  for /f "usebackq eol=# tokens=1,* delims==" %%K in (".env") do (
    set "_K=%%K"
    if defined _K (
      call set "_K=%%_K: =%%"
      if not defined %%_K%% set "%%_K%%=%%L"
    )
  )
  set "_K="
)

REM ---- Any argument means "run the full pipeline, no menu" ----
if not "%~1"=="" goto run_all

REM Interactive menu. Delayed expansion is enabled here (the .env load above
REM already ran without it) so the choice can be re-read through for /f, which
REM strips the stray CR that `set /p` keeps when stdin is redirected.
setlocal enabledelayedexpansion

:menu
cls
call :refresh_date
echo ============================================================
echo   SOCCER PICKS  -  local launcher
echo   run date: %RUN_DATE%
echo ------------------------------------------------------------
echo    [1]  Run everything     results + 4 markets + board + send + push
echo    [2]  Run everything, no Telegram send   let CI publish it
echo    [3]  Dry run            no send, no push  -  safe test run
echo    [4]  Rebuild the board  engines + board + curated only
echo    [5]  Send the board to Telegram now
echo    [6]  Fetch and settle results only
echo    [7]  Consolidate reports only
echo    [8]  Commit and push only
echo    [9]  Run the test suite
echo    [10] Open this folder
echo    [11] Predict ahead      one board for the next N days
echo    [12] Cross-check picks  vs Statarea / Forebet / TotalCorner  + Telegram digest
echo    [0]  Exit
echo ============================================================
set "CHOICE="
set /p "CHOICE=Choose: "
for /f "delims=" %%C in ("!CHOICE!") do set "CHOICE=%%C"
if "!CHOICE!"=="" exit /b 0
if "!CHOICE!"=="1" goto m_full
if "!CHOICE!"=="2" goto m_nosend
if "!CHOICE!"=="3" goto m_dry
if "!CHOICE!"=="4" goto m_board
if "!CHOICE!"=="5" goto m_send
if "!CHOICE!"=="6" goto m_fetch
if "!CHOICE!"=="7" goto m_consolidate
if "!CHOICE!"=="8" goto m_git
if "!CHOICE!"=="9" goto m_tests
if "!CHOICE!"=="10" goto m_open
if "!CHOICE!"=="11" goto m_multi
if "!CHOICE!"=="12" goto m_crosscheck
if "!CHOICE!"=="0" exit /b 0
goto menu

:m_full
set "SKIP_SEND="
set "SKIP_PUSH="
set "INTERACTIVE=1"
goto run_all

:m_nosend
set "SKIP_SEND=1"
set "SKIP_PUSH="
set "INTERACTIVE=1"
goto run_all

:m_dry
set "SKIP_SEND=1"
set "SKIP_PUSH=1"
set "INTERACTIVE=1"
goto run_all

:m_multi
echo.
echo === PREDICT AHEAD (publish window) ===
echo   One board covering the next N days, today included.
set "PDAYS="
set /p "PDAYS=Days to publish (1-14, blank cancels): "
for /f "delims=" %%D in ("!PDAYS!") do set "PDAYS=%%D"
if not defined PDAYS goto menu
echo(!PDAYS!| findstr /R "^[0-9][0-9]*$" >nul
if errorlevel 1 (
  echo   Please enter a whole number of days.
  pause
  goto menu
)
if !PDAYS! LSS 1 set "PDAYS=1"
if !PDAYS! GTR 14 set "PDAYS=14"
set "PUBLISH_DAYS=!PDAYS!"
set "SKIP_SEND="
set "SKIP_PUSH="
set "INTERACTIVE=1"
goto run_all

:m_crosscheck
echo.
echo === CROSS-CHECK vs OTHER SITES (optional, flag-only) ===
echo   Compares the current board against Statarea + Forebet + TotalCorner.
echo   It NEVER changes, filters, or vetoes a pick - it only prints flags.
call :refresh_date
call :step_crosscheck
echo.
pause
goto menu

:m_board
echo.
echo === REBUILD BOARD ONLY (no fetch, no send, no push) ===
call :refresh_date
call :step_engines
if errorlevel 1 goto :error
call :step_board
if errorlevel 1 goto :error
call :step_curated
echo.
pause
goto menu

:m_send
call :refresh_date
call :step_send
echo.
pause
goto menu

:m_fetch
call :step_fetch
if errorlevel 1 goto :error
call :step_update_manual
if errorlevel 1 goto :error
call :step_stats
call :step_caution
echo.
pause
goto menu

:m_consolidate
call :step_consolidate
echo.
pause
goto menu

:m_git
call :step_git
echo.
pause
goto menu

:m_tests
echo.
echo === TEST SUITE ===
python test_regressions.py
echo.
pause
goto menu

:m_open
start "" "%~dp0"
goto menu

REM ============================================================
REM  Full pipeline
REM ============================================================
:run_all
call :refresh_date
echo.
echo ============================================================
echo   Running pipeline for %RUN_DATE%
echo ============================================================

call :step_fetch
if errorlevel 1 goto :error
call :step_update_manual
if errorlevel 1 goto :error
call :step_stats
call :step_caution
call :step_engines
if errorlevel 1 goto :error
call :step_board
if errorlevel 1 goto :error
call :step_curated

if defined SKIP_SEND (
  echo.
  echo === TELEGRAM SEND ^(skipped^) ===
  echo   --no-send: the CI publish-daily job will deliver this board --
) else (
  call :step_send
)

call :step_consolidate

if defined SKIP_PUSH (
  echo.
  echo === COMMIT + PUSH ^(skipped^) ===
  echo   --no-push: nothing was uploaded --
) else (
  call :step_git
)

goto :show_board

:show_board
echo.
echo ============================================================
echo              DAILY PREDICTIONS for %RUN_DATE%
echo ============================================================
echo.
type telegram.txt
echo.
echo ============================================================
echo  Files: ou.txt, hw.txt, btts.txt, oo05.txt, ou_world.txt, hw_world.txt, btts_world.txt, oo05_world.txt, bb_hw.txt, bb_q4.txt, telegram.txt, curated.txt, curated.json
echo  Telegram sections: ou_telegram.txt, btts_telegram.txt, hw_telegram.txt, oo05_telegram.txt, bb_hw_telegram.txt, bb_q4_telegram.txt (+ the *_world.txt world-league sections)
echo  VIP reports: btts_vip_report_*.txt, over_under_vip_report_*.txt, home_win_vip_report_*.txt, over05_team_goal_vip_report_*.txt, basketball_home_win_vip_report_*.txt, basketball_q4_under_vip_report_*.txt
echo  Resend to Telegram:  run_local.bat %RUN_DATE% --no-push  then pick [5]
echo ============================================================
if defined INTERACTIVE goto menu_pause
pause
exit /b 0

:menu_pause
echo.
pause
REM A publish window chosen from option [11] applies to that run only.
set "PUBLISH_DAYS=1"
goto menu

REM ============================================================
REM  Pipeline steps (each returns non-zero errorlevel on failure)
REM ============================================================
:refresh_date
REM Recompute the run date only when it was auto-derived (no explicit argument),
REM so a launcher left open past midnight cannot pin a stale date. An explicit
REM date argument always wins.
if not defined RUN_DATE_EXPLICIT (
  for /f %%I in ('powershell -NoProfile -Command "Get-Date -Format yyyy-MM-dd"') do set "RUN_DATE=%%I"
)
exit /b 0

:step_fetch
echo.
echo === FETCH RESULTS ===
python fetch_results.py --days 3
if errorlevel 1 exit /b 1
echo --- done ---
exit /b 0

:step_update_manual
echo.
echo === UPDATE MANUAL (auto-fill scores, mark never-played rows) ===
python update_manual_results.py
if errorlevel 1 exit /b 1
echo --- done ---
exit /b 0

:step_stats
echo.
echo === COLLECT FLASHSCORE SHOT STATS (forward-accumulating dataset) ===
REM Optional and flag-only: appends per-match shots/possession/corners to
REM flashscore_stats.db for a later analysis layer. Never touches picks.
REM --max-seconds bounds the step so a busy day (hundreds of matches) can never
REM make the pipeline look hung; it stops cleanly and the next run resumes where
REM it left off (already-stored matches are skipped).
python collect_flashscore_stats.py --days 3 --max-seconds 240
if errorlevel 1 (
  echo   WARNING: collect_flashscore_stats.py returned non-zero ^(optional step; picks unchanged^)
) else (
  echo   --- done ^(shot stats appended^) ---
)
exit /b 0

:step_caution
echo.
echo === SETTLE CAUTION PICKS (blocked clubs, tracked separately) ===
REM Settles pending home-win caution picks into caution_history.json. These are
REM never picks and never touch the main stats. Optional: never fails the run.
python -c "import prediction_tracker; prediction_tracker.settle_caution_predictions()"
if errorlevel 1 (
  echo   WARNING: caution settlement returned non-zero ^(optional step^)
) else (
  echo   --- done ---
)
exit /b 0

:step_engines
echo.
echo === OVER/UNDER 2.5 ===
python over25_soccerbase.py %RUN_DATE% --publish-date %RUN_DATE% --publish-days %PUBLISH_DAYS% > ou.txt 2> ou_errors.txt
if errorlevel 1 exit /b 1
echo --- done ---
echo.
echo === HOME WIN ===
python home_win_soccerbase.py %RUN_DATE% --publish-date %RUN_DATE% --publish-days %PUBLISH_DAYS% > hw.txt 2> hw_errors.txt
if errorlevel 1 exit /b 1
echo --- done ---
echo.
echo === BTTS ===
python btts_soccerbase.py %RUN_DATE% --publish-date %RUN_DATE% --publish-days %PUBLISH_DAYS% > btts.txt 2> btts_errors.txt
if errorlevel 1 exit /b 1
echo --- done ---
echo.
echo === OVER 0.5 TEAM GOAL ===
python oo05_soccerbase.py %RUN_DATE% --publish-date %RUN_DATE% --publish-days %PUBLISH_DAYS% > oo05.txt 2> oo05_errors.txt
if errorlevel 1 exit /b 1
echo --- done ---
call :step_world
call :step_bball
exit /b 0

:step_world
REM World-league pass: the same four engines again with SOCCER_SOURCE=flashscore,
REM so fixtures + form come from the Flashscore day/match feeds. That covers the
REM worldwide leagues Soccerbase omits (Egypt, Oman, Saudi, ...). Best-effort: a
REM feed hiccup only warns and leaves the previous *_telegram_world.txt in place.
echo.
echo === WORLD-LEAGUE PASS (SOCCER_SOURCE=flashscore) ===
REM Grow the forward-accumulated results store that the engine form merge reads.
python soccer_data.py --collect --days 8
if errorlevel 1 echo   WARNING: soccer_data.py --collect returned non-zero ^(optional; picks unchanged^)
set "_SOCCER_SOURCE_SAVED=%SOCCER_SOURCE%"
set "SOCCER_SOURCE=flashscore"
python over25_soccerbase.py %RUN_DATE% --publish-date %RUN_DATE% --publish-days %PUBLISH_DAYS% > ou_world.txt 2> ou_world_errors.txt
if errorlevel 1 echo   WARNING: world over/under pass returned non-zero ^(optional^)
python home_win_soccerbase.py %RUN_DATE% --publish-date %RUN_DATE% --publish-days %PUBLISH_DAYS% > hw_world.txt 2> hw_world_errors.txt
if errorlevel 1 echo   WARNING: world home-win pass returned non-zero ^(optional^)
python btts_soccerbase.py %RUN_DATE% --publish-date %RUN_DATE% --publish-days %PUBLISH_DAYS% > btts_world.txt 2> btts_world_errors.txt
if errorlevel 1 echo   WARNING: world btts pass returned non-zero ^(optional^)
python oo05_soccerbase.py %RUN_DATE% --publish-date %RUN_DATE% --publish-days %PUBLISH_DAYS% > oo05_world.txt 2> oo05_world_errors.txt
if errorlevel 1 echo   WARNING: world over-0.5 pass returned non-zero ^(optional^)
set "SOCCER_SOURCE=%_SOCCER_SOURCE_SAVED%"
set "_SOCCER_SOURCE_SAVED="
echo --- done ---
exit /b 0

:step_bball
REM Basketball engines: optional and network-dependent (Flashscore day feed).
REM They also refresh basketball_results.db, which the settlement pass in
REM fetch_results.py reads. A feed hiccup must not fail the whole run, so any
REM non-zero exit only warns and leaves the previous bb_*_telegram.txt in place.
echo.
echo === BASKETBALL HOME WIN ===
python basketball_home_win.py %RUN_DATE% --publish-date %RUN_DATE% --publish-days %PUBLISH_DAYS% > bb_hw.txt 2> bb_hw_errors.txt
if errorlevel 1 (
  echo   WARNING: basketball_home_win.py returned non-zero ^(needs the Flashscore feed; optional^)
) else (
  echo   --- done ---
)
echo.
echo === BASKETBALL 4TH QUARTER UNDER ===
python basketball_q4_under.py %RUN_DATE% --publish-date %RUN_DATE% --publish-days %PUBLISH_DAYS% > bb_q4.txt 2> bb_q4_errors.txt
if errorlevel 1 (
  echo   WARNING: basketball_q4_under.py returned non-zero ^(needs the Flashscore feed; optional^)
) else (
  echo   --- done ---
)
exit /b 0

:step_board
echo.
echo === TELEGRAM BUILD ===
python build_telegram_daily.py --date %RUN_DATE% --ou-output ou_telegram.txt --btts-output btts_telegram.txt --hw-output hw_telegram.txt --oo05-output oo05_telegram.txt --bb-hw-output bb_hw_telegram.txt --bb-q4-output bb_q4_telegram.txt --ou-world-output ou_telegram_world.txt --btts-world-output btts_telegram_world.txt --hw-world-output hw_telegram_world.txt --oo05-world-output oo05_telegram_world.txt --out telegram.txt
if errorlevel 1 exit /b 1
echo --- done ---
exit /b 0

:step_curated
echo.
echo === CURATED PICKS (research-calibrated filter) ===
python curate_picks.py --date %RUN_DATE% --publish-days %PUBLISH_DAYS% --out-txt curated.txt --out-json curated.json
if errorlevel 1 (
  echo   WARNING: curate_picks.py returned non-zero ^(see above; optional step^)
) else (
  echo   --- done ^(curated.txt + curated.json saved^) ---
)
exit /b 0

:step_crosscheck
echo.
echo === CROSS-CHECK vs OTHER SITES (Statarea + TotalCorner) ===
echo   Prints the table here AND posts an agree-only digest to Telegram.
python site_crosscheck.py --date %RUN_DATE% --telegram
if errorlevel 1 (
  echo   WARNING: site_crosscheck.py returned non-zero ^(optional step; picks unchanged^)
) else (
  echo   --- done ^(flag-only; no picks/txt changed^) ---
)
exit /b 0

:step_send
echo.
echo === TELEGRAM SEND (credentials from .env) ===
set "DATE=%RUN_DATE%"
python send_local_telegram.py
if errorlevel 1 (
  echo   WARNING: Telegram was not sent. Check TELEGRAM_BOT_TOKEN / TELEGRAM_CHAT_ID in .env.
) else (
  echo   --- send complete ---
)
exit /b 0

:step_consolidate
echo.
echo === CONSOLIDATE REPORTS (archive pick digests + prune dated files) ===
REM Runs AFTER curate_picks.py (which reads the *_vip_report_*.txt files) and
REM AFTER the Telegram send, so it never deletes an input still in use.
python consolidate_reports.py
if errorlevel 1 (
  echo   WARNING: consolidate_reports.py returned non-zero ^(see above; optional step^)
) else (
  echo   --- done ^(reports_history.md updated; dated report files pruned^) ---
)
exit /b 0

:step_git
echo.
echo === COMMIT + PUSH ===
git status --porcelain > _git_status.txt 2>&1
for /f %%A in ('findstr /R "." _git_status.txt ^| find /C /V ""') do set "DIRTY=%%A"
del _git_status.txt 2>nul

if "%DIRTY%"=="0" (
  echo   no working changes - nothing to commit or push
  exit /b 0
)

git config user.name >nul 2>&1
if errorlevel 1 git config user.name "Local Run (run_local.bat)"
git config user.email >nul 2>&1
if errorlevel 1 git config user.email "local@run-local.invalid"

echo   -- pulling latest origin/main (rebase + autostash) --
git pull --rebase --autostash origin main 2>&1
set "PULL_RC=%errorlevel%"

REM A conflicted autostash pop (or rebase) can leave conflict markers in the
REM working tree and still report success. Committing those markers corrupts
REM JSON/CSV data (the history wipe of 2026-11-07), so hand the tree to the
REM resolver before staging anything. It union-merges the append-only data
REM files, takes one clean side for the regenerable boards, and aborts cleanly
REM if it meets a conflict it does not recognise.
python resolve_git_conflicts.py
set "RES_RC=%errorlevel%"

if "%RES_RC%"=="2" goto git_conflicts_unresolved
if "%RES_RC%"=="1" goto git_conflicts_unresolved

REM A non-zero pull with nothing to resolve means the failure was not a merge
REM conflict - usually a network or auth problem. Bail instead of committing
REM on top of a half-updated branch.
if "%RES_RC%"=="0" if not "%PULL_RC%"=="0" (
  echo   WARNING: git pull --rebase returned errorlevel %PULL_RC% and no conflicts needed resolving.
  echo   This is usually a network or auth problem. Nothing was staged or pushed.
  exit /b 0
)

REM Stage AFTER the pull: --autostash reapplies the stash without restoring the
REM index, so anything staged before the pull comes back unstaged and the
REM commit below would find nothing to commit.
git add -A 2>nul

git commit -m "Local run: predictions, reports, curated picks, results update (%RUN_DATE%)" 2>&1
if errorlevel 1 (
  echo   nothing new to commit after pull rebase
  exit /b 0
)
echo   --- commit done ---

REM Authenticated push: build an inline https URL from GITHUB_PAT when present,
REM so the token is never written to git config. Delayed expansion is enabled
REM for this block only, which is what makes !VAR! inside the if-blocks work.
setlocal enabledelayedexpansion
set "PUSH_TARGET=origin main"
if defined GITHUB_PAT (
  set "PUSH_URL="
  for /f "usebackq delims=" %%U in (`git remote get-url origin 2^>nul`) do set "ORIGIN_URL=%%U"
  if defined ORIGIN_URL (
    echo !ORIGIN_URL! | findstr /ri "https://github.com/" >nul && (
      for /f "tokens=2,* delims=/" %%A in ("!ORIGIN_URL!") do set "REST=%%B"
      if defined REST set "PUSH_URL=https://x-access-token:!GITHUB_PAT!@github.com/!REST!"
    )
    if not defined PUSH_URL (
      echo !ORIGIN_URL! | findstr /ri "git@github.com:" >nul && (
        for /f "tokens=2 delims=:" %%A in ("!ORIGIN_URL!") do set "PATH_PART=%%A"
        if defined PATH_PART set "PUSH_URL=https://x-access-token:!GITHUB_PAT!@github.com/!PATH_PART!"
      )
    )
    if defined PUSH_URL (
      echo   -- using authenticated push URL from GITHUB_PAT in .env --
      set "PUSH_TARGET=!PUSH_URL! main"
    ) else (
      echo   WARNING: GITHUB_PAT is set but the origin URL could not be rewritten; trying a plain push.
    )
  )
)
git push !PUSH_TARGET! 2>&1
if errorlevel 1 (
  echo   WARNING: git push failed. If it is an auth error, verify GITHUB_PAT in .env has 'repo' scope.
) else (
  echo   --- push complete ---
)
endlocal
exit /b 0

:git_conflicts_unresolved
REM resolve_git_conflicts.py could not merge a conflict on its own. It has
REM already aborted any in-progress rebase, so the tree is back in its
REM pre-pull state - just leave it for a human instead of committing markers.
echo   ERROR: unresolved git conflicts remain ^(see the resolver output above^).
echo   Nothing was staged or pushed. Fix the files, then re-run.
exit /b 1

REM ============================================================
REM  Failure handler
REM ============================================================
:error
set "ERRLEV=%errorlevel%"
echo.
echo ############################################################
echo Pipeline failed with exit code %ERRLEV%.
echo Check error files: ou_errors.txt, hw_errors.txt, btts_errors.txt, oo05_errors.txt (world pass: *_world_errors.txt)
echo ############################################################
pause
if defined INTERACTIVE goto menu
exit /b %ERRLEV%
