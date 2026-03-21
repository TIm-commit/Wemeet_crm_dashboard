' HubSpot Dashboard - 백그라운드 실행 (창 없이)
' 더블클릭하면 백그라운드에서 서버가 시작됩니다.
' 종료: 작업관리자에서 python.exe 프로세스 종료

Set WshShell = CreateObject("WScript.Shell")
WshShell.CurrentDirectory = CreateObject("Scripting.FileSystemObject").GetParentFolderName(WScript.ScriptFullName)

WshShell.Environment("Process")("PYTHONPATH") = WshShell.CurrentDirectory & "\backend"

' 0 = 창 숨김, False = 완료 대기 안 함
WshShell.Run "python -m uvicorn app.main:app --host 0.0.0.0 --port 8000", 0, False

WScript.Echo "HubSpot Dashboard started in background!" & vbCrLf & "http://localhost:8000" & vbCrLf & vbCrLf & "To stop: Task Manager > python.exe > End Task"
