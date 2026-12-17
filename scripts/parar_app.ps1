param(
    [switch]$Silencioso
)

$ErrorActionPreference = "SilentlyContinue"
$Projeto = Split-Path -Parent $PSScriptRoot
$LogsDir = Join-Path $Projeto "logs"
$PidsFile = Join-Path $LogsDir "pids.json"

function Escrever($Texto, $Cor = "Gray") {
    if (-not $Silencioso) {
        Write-Host $Texto -ForegroundColor $Cor
    }
}

Escrever "============================================================" "Cyan"
Escrever "  B3 AI Trader - Encerrando todas as instancias" "Cyan"
Escrever "============================================================" "Cyan"

$encerrados = @()

# 1. Encerra PIDs registrados na ultima inicializacao
if (Test-Path $PidsFile) {
    try {
        $reg = Get-Content $PidsFile -Raw | ConvertFrom-Json
        foreach ($prop in $reg.PSObject.Properties) {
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

# 2. Varredura segura por linha de comando (remove duplicados/orfaos deste projeto)
$alvos = @(
    "ponte_macos.py",
    "executor.py",
    "cam3_gemini_agent.py",
    "injetor_cripto.py"
)

$procs = Get-CimInstance Win32_Process -Filter "Name like 'python%'" -ErrorAction SilentlyContinue
foreach ($p in $procs) {
    $cmd = [string]$p.CommandLine
    if (-not $cmd) { continue }
    # Nao encerra processos do perfil B3 (.env.b3)
    if ($cmd -match "\.env\.b3") { continue }

    $ehDoProjeto = $false
    if ($cmd -match "uvicorn" -and $cmd -match "main:app" -and ($cmd -match "8000" -or $cmd -match [regex]::Escape($Projeto))) {
        $ehDoProjeto = $true
    } else {
        foreach ($a in $alvos) {
            if ($cmd -match [regex]::Escape($a)) {
                $ehDoProjeto = $true
                break
            }
        }
    }

    if ($ehDoProjeto) {
        Stop-Process -Id $p.ProcessId -Force -ErrorAction SilentlyContinue
        $encerrados += "PID $($p.ProcessId)"
    }
}

# 3. Encerra Redis local apenas se o perfil B3 nao estiver usando
$b3Ativo = [bool](Get-NetTCPConnection -LocalPort 8001 -State Listen -ErrorAction SilentlyContinue)
$redisCli = Join-Path $Projeto "tools\redis\redis-cli.exe"
if (-not $b3Ativo) {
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

# Aguarda porta 8000 liberar (ate 3s)
for ($i = 0; $i -lt 6; $i++) {
    $emUso = Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue
    if (-not $emUso) { break }
    Start-Sleep -Milliseconds 500
}

if ($encerrados.Count -gt 0) {
    Escrever ("[OK] Processos encerrados: " + (($encerrados | Select-Object -Unique) -join ", ")) "Green"
} else {
    Escrever "[INFO] Nenhuma instancia do B3 AI Trader estava rodando." "Yellow"
}

$portaLivre = -not (Get-NetTCPConnection -LocalPort 8000 -State Listen -ErrorAction SilentlyContinue)
if ($portaLivre) {
    Escrever "[OK] Porta 8000 liberada." "Green"
} else {
    Escrever "[AVISO] Ainda ha um processo usando a porta 8000." "Red"
}

if (-not $Silencioso) {
    Write-Host ""
    Write-Host "Fechando esta janela em 4 segundos..." -ForegroundColor DarkGray
    Start-Sleep -Seconds 4
}
