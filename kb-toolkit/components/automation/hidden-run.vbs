' hidden-run.vbs - run a PowerShell script with NO visible console window.
'
' Why: the three nightly tasks used LogonType=Interactive, so Task Scheduler
' allocated a VISIBLE console window on the desktop. On 2026-11-11 that window
' was closed by hand, which killed every attached process (PowerShell died with
' 0xC000013A, the Node CLI logged "[ProcessExit] signal | reason=SIGHUP") and
' all three tasks died silently at 22:31:10.
'
' Fix: launch through wscript.exe (GUI host, no console) with window style 0.
' bWaitOnReturn=True keeps the scheduled task "Running" until the script ends,
' and WScript.Quit(rc) propagates the real exit code back to Task Scheduler
' (otherwise every run would look like exit code 0).
'
' Usage: wscript.exe //nologo "hidden-run.vbs" "<script.ps1>" [args...]
Option Explicit

Dim sh, cmd, i, rc

If WScript.Arguments.Count < 1 Then
    WScript.Quit 2
End If

cmd = "powershell.exe -NoProfile -ExecutionPolicy Bypass -File """ & WScript.Arguments(0) & """"
For i = 1 To WScript.Arguments.Count - 1
    cmd = cmd & " " & WScript.Arguments(i)
Next

Set sh = CreateObject("WScript.Shell")
rc = sh.Run(cmd, 0, True)
WScript.Quit rc
