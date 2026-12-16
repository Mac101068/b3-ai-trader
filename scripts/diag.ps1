Write-Output "=== TCP LISTEN 8000/6379/5555 ==="
Get-NetTCPConnection -State Listen -ErrorAction SilentlyContinue | Where-Object { $_.LocalPort -in 8000,6379,5555 } | Select-Object LocalPort,OwningProcess | Format-Table -AutoSize
Write-Output "=== PYTHON PROCESSES ==="
Get-CimInstance Win32_Process -Filter "Name like 'python%'" | Select-Object ProcessId,CommandLine | Format-List
Write-Output "=== DOCKER PROCESSES ==="
Get-Process -Name "*docker*" -ErrorAction SilentlyContinue | Select-Object Id,ProcessName | Format-Table -AutoSize
Write-Output "=== API STATUS ==="
try { $r = Invoke-WebRequest -UseBasicParsing -Uri "http://127.0.0.1:8000/api/status" -TimeoutSec 3; Write-Output $r.Content } catch { Write-Output "API FAIL: $($_.Exception.Message)" }
