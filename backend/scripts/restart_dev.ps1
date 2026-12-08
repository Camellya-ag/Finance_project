# restart dev backend: kill old uvicorn instances, start one fresh on 8010 with the venv
$procs = Get-CimInstance Win32_Process -Filter "Name='python.exe'" | Where-Object { $_.CommandLine -match 'uvicorn app.main:app' }
if ($procs) { Stop-Process -Id $procs.ProcessId -Force -ErrorAction SilentlyContinue }
Start-Sleep -Seconds 1
Start-Process -FilePath "D:\document\jingrong\backend\.venv\Scripts\python.exe" -ArgumentList '-m','uvicorn','app.main:app','--host','127.0.0.1','--port','8010','--no-access-log' -WindowStyle Hidden -WorkingDirectory 'D:\document\jingrong\backend'
Start-Sleep -Seconds 5
