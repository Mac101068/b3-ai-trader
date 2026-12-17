param(
    [switch]$Silencioso
)

$ErrorActionPreference = "SilentlyContinue"
$Projeto = Split-Path -Parent $PSScriptRoot
$LogsDir = Join-Path $Projeto "logs"
$PidsFile = Join-Path $LogsDir "pids_b3.json"

function Escrever($Texto, $Cor = "Gray") {
    if (-not $Silencioso) {
        Write-Host $Texto -ForegroundColor $Cor
    }
}

Escrever "============================================================" "Cyan"
Escrever "  B3 AI Trader (B3 WIN/WDO) - Encerrando instancias" "Cyan"
Escrever "============================================================" "Cyan"

$encerrados = @()

if (Test-Path $PidsFile) {
    try {
        $reg = Get-Content $PidsFile -Raw | ConvertFrom-Json
        foreach ($prop in $reg.PSObject.Properties) {
            if ($prop.Name -eq "redis") { continue }
            $pidVal = [int]$prop.Value
            $proc = Get-Process -Id $pidVal -ErrorAction SilentlyContinue
            if ($proc -and $proc.ProcessName -like "python*") {
                Stop-Process -Id $pidVal -Force -ErrorAction SilentlyContinue
                $encerrados += "$($prop.Name) (PID $pidVal)"
            }
        }
    } catch {}
    Remove-Item $PidsFile -Force -ErrorAction SilentlyContinue
}

# Encerra apenas processos do perfil B3 (.env.b3 ou porta 8001) — NUNCA toca no Forex/Ouro (:8000)
$procs = Get-CimInstance Win32_Process -Filter "Name like 'python%'" -ErrorAction SilentlyContinue
foreach ($p in $procs) {
    $cmd = [string]$p.CommandLine
    if (-not $cmd) { continue }
    if ($cmd -match "\.env\.b3" -or ($cmd -match "uvicorn" -and $cmd -match "8001")) {
        Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
        $encerrados += "PID $($p.ProcessId)"
    }
}

# Encerra Redis local apenas se o perfil Forex/Ouro (:8000) nao estiver rodando
$forexAtivo = [bool](Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue)
$redisCli = Join-Path $Projeto "tools\redis\redis-cli.exe"
if (-not $forexAtivo) {
    $redisProcs = Get-CimInstance Win32_Process -Filter "Name = 'redis-server.exe'" -ErrorAction SilentlyContinue
    foreach ($rp in $redisProcs) {
        $rcmd = [string]$rp.CommandLine
        if ($rcmd -match [regex]::Escape($Projeto) -or $rcmd -match "redis-local\.conf") {
            if (Test-Path $redisCli) {
                & $redisCli -h 127.0.0.1 -p 6379 SHUTDOWN SAVE 2>$null | Out-Null
                Start-Sleep -Milliseconds 300
            }
            Stop-Process -Id $rp.ProcessId -Force -ErrorAction SilentlyContinue
            $encerrados += "redis (PID $($rp.ProcessId))"
        }
    }
}

for ($i = 0; $i -lt 6; $i++) {
    $emUso = Get-NetTCPConnection -LocalPort 8001 -State Listen -ErrorAction SilentlyContinue
    if (-not $emUso) { break }
    Start-Sleep -Milliseconds 500
}

if ($encerrados.Count -gt 0) {
    Escrever ("[OK] Instancias B3 encerradas: " + (($encerrados | Select-Object -Unique) -join ", ")) "Green"
} else {
    Escrever "[INFO] Nenhuma instancia B3 estava rodando." "Yellow"
}

if (-not $Silencioso) {
    Write-Host ""
    Write-Host "Fechando esta janela em 4 segundos..." -ForegroundColor DarkGray
    Start-Sleep -Seconds 4
}
