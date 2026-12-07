' Hidden launcher for the Jarvis daily refresh.
' Runs run_daily.bat with no visible console window (0 = hidden, False = don't wait).
Set sh = CreateObject("WScript.Shell")
sh.Run """REPLACE_WITH_FULL_PATH\run_daily.bat""", 0, False
