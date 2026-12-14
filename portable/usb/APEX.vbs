' APEX: double-click to start, with no black window.
' Starts the local models from this stick and the APEX panel at the top of the screen, the
' same as "Start APEX (Windows).bat" but without a console. Close the panel, or choose Quit on
' the APEX icon by the clock, to stop it. What it does is written to data\logs\launcher.log.
Option Explicit
Dim fso, sh, here, py, extra, i
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
here = fso.GetParentFolderName(WScript.ScriptFullName)
py = here & "\runtime\win-x64\python\pythonw.exe"
If Not fso.FileExists(py) Then
  MsgBox "This stick has no Windows runtime yet. On a laptop with internet run:" & vbCrLf & vbCrLf & _
         "python portable\prepare.py --dest """ & here & """ --platforms win-x64", vbExclamation, "APEX"
  WScript.Quit 2
End If
extra = ""
For i = 0 To WScript.Arguments.Count - 1
  extra = extra & " """ & WScript.Arguments(i) & """"
Next
sh.CurrentDirectory = here
' 0 = no window; False = don't wait (the launcher keeps running in the background).
sh.Run """" & py & """ """ & here & "\app\launch.py"" --no-console" & extra, 0, False
