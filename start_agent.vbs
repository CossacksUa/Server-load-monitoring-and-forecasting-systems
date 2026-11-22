' Запуск агента SysMonitor у фоні (без вікна консолі).
' ВАЖЛИВО: спершу один раз запустіть агента вручну (python agent.py або SysMonitorAgent.exe),
' щоб ввести адресу сервера та agent_token — вони збережуться у config.json.
Set fso = CreateObject("Scripting.FileSystemObject")
Set sh = CreateObject("WScript.Shell")
folder = fso.GetParentFolderName(WScript.ScriptFullName)
sh.CurrentDirectory = folder

If fso.FileExists(folder & "\SysMonitorAgent.exe") Then
    sh.Run """" & folder & "\SysMonitorAgent.exe""", 0, False
Else
    sh.Run "pythonw """ & folder & "\agent.py""", 0, False
End If
