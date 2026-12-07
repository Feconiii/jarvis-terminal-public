@echo off
REM Jarvis laptop mirror (2026-09-05). Replaces run_daily.bat as the scheduled job: the terminal now
REM refreshes itself on the droplet; this laptop only pulls the result so the desktop dashboard and
REM the Claude Code skills read the same data as the phone. Run by the JarvisMirror task at logon
REM and hourly (also fine by hand:  ! python mirror_from_droplet.py).
setlocal
set PYTHONUTF8=1
set PY=python
cd /d "%~dp0"
echo [%date% %time%] mirror pull... >> logs\mirror.log
%PY% mirror_from_droplet.py >> logs\mirror.log 2>&1
if errorlevel 1 (
  echo [%date% %time%] MIRROR FAILED - previous mirror kept >> logs\mirror.log
  endlocal
  exit /b 1
)
endlocal
exit /b 0
