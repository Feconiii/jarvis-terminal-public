@echo off
REM Jarvis daily refresh. Run by the JarvisDailyRefresh scheduled task via run_daily_hidden.vbs.
REM
REM 2026-08-09: this file used to run all three steps with no error checking and then echo
REM "Done - data, scoring, dashboard rebuilt." unconditionally. Combined with the .vbs not
REM waiting on the process, the scheduled task showed LastTaskResult=0 and zero missed runs
REM for months while the pipeline was shipping stale data. Every step is now checked, the
REM summary line states what ACTUALLY happened, and a failure exits non-zero.

setlocal
set PYTHONUTF8=1
set PY=python
set LOG=logs\daily_run.log
cd /d "%~dp0"

echo [%date% %time%] Starting daily Jarvis refresh... >> %LOG%
set FAILED=

REM Phone inbox (2026-09-04): apply calls he made from his phone BEFORE the data refresh, so a
REM stop set from the gym is watched by the level monitor (run_data step 10) tonight.
%PY% inbox_apply.py >> %LOG% 2>&1
if errorlevel 1 (
  echo [%date% %time%] ERROR: inbox_apply.py exited %errorlevel% ^(phone calls stay queued^) >> %LOG%
  set FAILED=%FAILED% inbox
)

%PY% run_data.py >> %LOG% 2>&1
if errorlevel 1 (
  echo [%date% %time%] ERROR: run_data.py exited %errorlevel% >> %LOG%
  set FAILED=%FAILED% run_data
)

%PY% run_scoring.py --no-ai >> %LOG% 2>&1
if errorlevel 1 (
  echo [%date% %time%] ERROR: run_scoring.py exited %errorlevel% >> %LOG%
  set FAILED=%FAILED% run_scoring
)

%PY% build_dashboard.py >> %LOG% 2>&1
if errorlevel 1 (
  echo [%date% %time%] ERROR: build_dashboard.py exited %errorlevel% >> %LOG%
  set FAILED=%FAILED% build_dashboard
)

REM Phone snapshot (2026-09-03): a scrubbed copy of the terminal (no dollars) to the
REM terminal-data branch so /jarvis works from his phone while this laptop sleeps.
REM Runs after the dashboard because it reads the dashboard's baked DATA.
%PY% publish_terminal.py >> %LOG% 2>&1
if errorlevel 1 (
  echo [%date% %time%] ERROR: publish_terminal.py exited %errorlevel% ^(phone snapshot NOT updated^) >> %LOG%
  set FAILED=%FAILED% publish
)

REM Independent verdict on the DATA, regardless of what the steps above claimed.
REM Exits 1 when any feed is stale/broken and pushes one ntfy alert naming the fix.
%PY% data_health.py --alert >> %LOG% 2>&1
if errorlevel 1 (
  echo [%date% %time%] WARNING: data_health reported stale/broken feeds ^(alert pushed^) >> %LOG%
  set FAILED=%FAILED% data_health
)

if defined FAILED (
  echo [%date% %time%] FINISHED WITH PROBLEMS:%FAILED% >> %LOG%
  endlocal
  exit /b 1
)

echo [%date% %time%] OK - data, scoring, dashboard rebuilt; all feeds fresh. >> %LOG%
endlocal
exit /b 0
