' Jarvis Terminal launcher — opens the self-contained HTML dashboard in your default
' browser. No Streamlit, no server, no internet. Instant. (The data is kept fresh by the
' daily background refresh; this just opens the latest build.)
Set WshShell = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
scriptDir = fso.GetParentFolderName(WScript.ScriptFullName)
dash = scriptDir & "\output\jarvis_dashboard.html"

If fso.FileExists(dash) Then
    ' Open the dashboard in the default browser.
    WshShell.Run """" & dash & """", 1, False
Else
    ' First run / never built — build it once (hidden), then open.
    WshShell.CurrentDirectory = scriptDir
    WshShell.Run "cmd /c run_daily.bat", 0, True
    If fso.FileExists(dash) Then WshShell.Run """" & dash & """", 1, False
End If
