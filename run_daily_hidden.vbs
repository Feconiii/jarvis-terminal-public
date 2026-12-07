' Jarvis Terminal — hidden launcher for the daily refresh.
' Called by the "JarvisDailyRefresh" scheduled task; runs run_daily.bat with no window.
'
' 2026-08-09: the third argument used to be False ("don't wait"), so this script exited
' immediately and Task Scheduler recorded LastTaskResult=0 the moment wscript launched —
' whatever the refresh went on to do. That is why the task showed a clean run history for
' months while the pipeline shipped stale data. Wait for the batch file and propagate its
' real exit code, so LastTaskResult finally means something.
Set sh = CreateObject("WScript.Shell")
rc = sh.Run("""REPLACE_WITH_FULL_PATH\run_daily.bat""", 0, True)
WScript.Quit(rc)
