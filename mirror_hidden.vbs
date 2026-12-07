' Jarvis Terminal — hidden launcher for the laptop MIRROR pull (2026-09-05).
' Called by the "JarvisMirror" scheduled task (at logon + hourly); runs mirror_daily.bat with no
' window, waits for it, and propagates its real exit code so LastTaskResult means something.
Set sh = CreateObject("WScript.Shell")
rc = sh.Run("""REPLACE_WITH_FULL_PATH\mirror_daily.bat""", 0, True)
WScript.Quit(rc)
