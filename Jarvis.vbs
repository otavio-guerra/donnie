' Atalho "Jarvis": liga o assistente se estiver desligado e abre o app. Sem janela de console.
Set sh = CreateObject("WScript.Shell")
Set fso = CreateObject("Scripting.FileSystemObject")
dir = fso.GetParentFolderName(WScript.ScriptFullName)

' pede para o Jarvis abrir o app (ele le este arquivo assim que estiver rodando)
fso.CreateTextFile(dir & "\ABRIR_APP", True).Close

running = False
Set procs = GetObject("winmgmts:\\.\root\cimv2").ExecQuery("SELECT CommandLine FROM Win32_Process WHERE Name='python.exe'")
For Each p In procs
  If Not IsNull(p.CommandLine) Then
    If InStr(p.CommandLine, "jarvis_hud") > 0 Then running = True
  End If
Next
If Not running Then
  If fso.FileExists(dir & "\PARAR") Then fso.DeleteFile dir & "\PARAR"
  sh.Run """" & dir & "\Iniciar_Jarvis.vbs""", 0, False
End If
