param(
    [switch]$NaoAbrirNavegador,
    [switch]$SemPausa
)

$ErrorActionPreference = "Stop"
$Host.UI.RawUI.WindowTitle = "B3 AI Trader (B3 WIN/WDO) - Inicializacao"

$Projeto = Split-Path -Parent $PSScriptRoot
$EnvFile = Join-Path $Projeto ".env.b3"
$BackendDir = Join-Path $Projeto "backend_api"
$LogsDir = Join-Path $Projeto "logs"
$RedisDataDir = Join-Path $LogsDir "redis_data"
$RedisDir = Join-Path $Projeto "tools\redis"
$RedisExe = Join-Path $RedisDir "redis-server.exe"
$RedisCli = Join-Path $RedisDir "redis-cli.exe"
$RedisConf = Join-Path $RedisDir "redis-local.conf"
$PidsFile = Join-Path $LogsDir "pids_b3.json"
$PararScript = Join-Path $PSScriptRoot "parar_b3.ps1"
$Mt5B3Exe = "C:\Program Files\MetaTrader 5 Terminal\terminal64.exe"
$UrlPainel = "http://localhost:8001/b3"
$UrlStatus = "http://127.0.0.1:8001/api/status"

$Python = "C:\Users\Lucas\AppData\Local\Programs\Python\Python312\python.exe"
if (-not (Test-Path $Python)) {
    $cmdPy = Get-Command python -ErrorAction SilentlyContinue
    if ($cmdPy) { $Python = $cmdPy.Source } else { throw "Python nao encontrado." }
}

if (-not (Test-Path $EnvFile)) {
    throw "Arquivo .env.b3 nao encontrado em $EnvFile"
}

New-Item -ItemType Directory -Path $LogsDir -Force | Out-Null
New-Item -ItemType Directory -Path $RedisDataDir -Force | Out-Null
New-Item -ItemType Directory -Path (Join-Path $Projeto "dados\caminhos_b3") -Force | Out-Null

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  B3 AI Trader - Perfil B3 (WIN/WDO · XP · SIMULADO)" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  Perfil    : .env.b3 (Redis DB 1 · Porta 8001)" -ForegroundColor DarkGray
Write-Host "  Terminal  : $Mt5B3Exe" -ForegroundColor DarkGray
Write-Host "  Modo      : SIMULADO (EXECUTOR_ENVIAR_MT5=0)" -ForegroundColor Yellow
Write-Host ""

# 1. Verifica se o MetaTrader 5 Terminal (XP B3) ja esta aberto (sem confundir com Tickmill)
$mt5B3Rodando = Get-CimInstance Win32_Process -Filter "Name = 'terminal64.exe'" -ErrorAction SilentlyContinue |
    Where-Object { $_.ExecutablePath -eq $Mt5B3Exe }
if ($mt5B3Rodando) {
    Write-Host "[OK] MetaTrader 5 Terminal (XP B3) ja esta aberto (PID $($mt5B3Rodando[0].ProcessId))." -ForegroundColor Green
} elseif (Test-Path $Mt5B3Exe) {
    Write-Host "[..] Abrindo MetaTrader 5 Terminal (XP B3)..." -ForegroundColor Yellow
    Start-Process -FilePath $Mt5B3Exe
    Start-Sleep -Seconds 3
    Write-Host "[OK] MetaTrader 5 Terminal (XP B3) iniciado." -ForegroundColor Green
} else {
    Write-Host "[AVISO] Terminal B3 nao encontrado em $Mt5B3Exe" -ForegroundColor Yellow
}

# 2. Encerra apenas instancias antigas da B3 (mantem Forex/Ouro intacto)
Write-Host "[..] Limpando instancias anteriores da B3..." -ForegroundColor Yellow
& $PararScript -Silencioso

# 2b. Reutiliza Redis local se ja estiver ativo (compartilhado com Forex em DB 0; B3 usa DB 1)
$pRedisId = 0
$redisOk = $false
if (Test-Path $RedisCli) {
    try {
        $pong = & $RedisCli -h 127.0.0.1 -p 6379 ping 2>$null
        if ($pong -match "PONG") { $redisOk = $true }
    } catch {}
}
if ($redisOk) {
    $rp = Get-Process -Name "redis-server" -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($rp) { $pRedisId = [int]$rp.Id }
    Write-Host "[OK] Redis local compartilhado ativo (PID $pRedisId, B3 isolada em DB 1)." -ForegroundColor Green
} elseif (Test-Path $RedisExe) {
    Write-Host "[0/4] Iniciando Redis local leve (127.0.0.1:6379)..." -ForegroundColor White
    $cfgWin = New-CimInstance -ClassName Win32_ProcessStartup -Property @{ ShowWindow = [uint16]0 } -ClientOnly
    $redisCmd = "`"$RedisExe`" `"$RedisConf`""
    $rRes = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
        CommandLine               = $redisCmd
        CurrentDirectory          = $RedisDir
        ProcessStartupInformation = $cfgWin
    }
    if ($rRes.ReturnValue -ne 0) {
        throw "Falha ao iniciar Redis local (ReturnValue=$($rRes.ReturnValue))"
    }
    $pRedisId = [int]$rRes.ProcessId
    for ($i = 0; $i -lt 25; $i++) {
        Start-Sleep -Milliseconds 200
        try {
            $pong = & $RedisCli -h 127.0.0.1 -p 6379 ping 2>$null
            if ($pong -match "PONG") { $redisOk = $true; break }
        } catch {}
    }
    if (-not $redisOk) { throw "Redis local nao respondeu PONG na porta 6379" }
    Write-Host "[OK] Redis local pronto (PID $pRedisId)." -ForegroundColor Green
}

function Iniciar-ServicoB3 {
    param(
        [string]$Nome,
        [string]$LogBase,
        [string]$ArgsLinha
    )
    $outLog = Join-Path $LogsDir "$LogBase.log"
    $errLog = Join-Path $LogsDir "$LogBase.err.log"
    if (Test-Path $outLog) { Remove-Item $outLog -Force -ErrorAction SilentlyContinue }
    if (Test-Path $errLog) { Remove-Item $errLog -Force -ErrorAction SilentlyContinue }

    $cfg = New-CimInstance -ClassName Win32_ProcessStartup -Property @{ ShowWindow = [uint16]0 } -ClientOnly
    $cmdLine = "cmd.exe /d /c `"`"$Python`" $ArgsLinha > `"$outLog`" 2> `"$errLog`"`""

    $res = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
        CommandLine               = $cmdLine
        CurrentDirectory          = $Projeto
        ProcessStartupInformation = $cfg
    }
    if ($res.ReturnValue -ne 0) {
        throw "Falha ao iniciar $Nome (ReturnValue=$($res.ReturnValue))"
    }

    $cmdPid = [int]$res.ProcessId
    $pyPid = $cmdPid
    for ($i = 0; $i -lt 20; $i++) {
        $filho = Get-CimInstance Win32_Process -Filter "ParentProcessId = $cmdPid AND Name like 'python%'" -ErrorAction SilentlyContinue | Select-Object -First 1
        if ($filho) {
            $pyPid = [int]$filho.ProcessId
            break
        }
        Start-Sleep -Milliseconds 100
    }

    return [pscustomobject]@{ Id = $pyPid; WrapperId = $cmdPid }
}

Write-Host "[1/4] Iniciando Backend Web B3 (porta 8001)..." -ForegroundColor White
$pBackend = Iniciar-ServicoB3 -Nome "backend_b3" -LogBase "backend_b3" -ArgsLinha "-m uvicorn main:app --app-dir `"$BackendDir`" --env-file `"$EnvFile`" --host 127.0.0.1 --port 8001"

Write-Host "[2/4] Iniciando Ponte MT5 B3 (WIN/WDO)..." -ForegroundColor White
$pPonte = Iniciar-ServicoB3 -Nome "ponte_b3" -LogBase "ponte_b3" -ArgsLinha "-u core_engine\ponte_macos.py --env-file `"$EnvFile`""

Write-Host "[3/4] Iniciando Executor B3 (MODO SIMULADO)..." -ForegroundColor White
$pExecutor = Iniciar-ServicoB3 -Nome "executor_b3" -LogBase "executor_b3" -ArgsLinha "-u core_engine\executor.py --env-file `"$EnvFile`""

Write-Host "[4/4] Iniciando Agente IA B3 (Camada 3)..." -ForegroundColor White
$pIa = Iniciar-ServicoB3 -Nome "agente_ia_b3" -LogBase "agente_ia_b3" -ArgsLinha "-u core_engine\cam3_gemini_agent.py --env-file `"$EnvFile`""

$pids = [ordered]@{
    redis     = $pRedisId
    backend   = $pBackend.Id
    ponte     = $pPonte.Id
    executor  = $pExecutor.Id
    agente_ia = $pIa.Id
}
$pids | ConvertTo-Json | Set-Content -Path $PidsFile -Encoding UTF8

Write-Host ""
Write-Host "[..] Aguardando painel B3 responder em $UrlStatus ..." -ForegroundColor Yellow
$apiOk = $false
for ($i = 0; $i -lt 30; $i++) {
    try {
        $resp = Invoke-WebRequest -Uri "$UrlStatus" -UseBasicParsing -TimeoutSec 2
        if ($resp.StatusCode -eq 200) {
            $apiOk = $true
            break
        }
    } catch {}
    Start-Sleep -Milliseconds 500
}

Write-Host ""
Write-Host "---------------- RESUMO INSTANCIAS B3 ----------------------" -ForegroundColor Cyan
Write-Host ("  [OK]   Redis Local  (PID {0} · DB 1)" -f $pRedisId) -ForegroundColor Green
Write-Host ("  [OK]   Backend B3   (PID {0} · :8001)" -f $pBackend.Id) -ForegroundColor Green
Write-Host ("  [OK]   Ponte B3     (PID {0})" -f $pPonte.Id) -ForegroundColor Green
Write-Host ("  [OK]   Executor B3  (PID {0} · SIMULADO)" -f $pExecutor.Id) -ForegroundColor Green
Write-Host ("  [OK]   Agente IA B3 (PID {0})" -f $pIa.Id) -ForegroundColor Green
if ($apiOk) {
    Write-Host "  [OK]   Painel B3 respondendo em $UrlPainel" -ForegroundColor Green
} else {
    Write-Host "  [AVISO] API B3 demorou para responder. Verifique logs\backend_b3.err.log" -ForegroundColor Yellow
}
Write-Host "------------------------------------------------------------" -ForegroundColor Cyan

if (-not $NaoAbrirNavegador -and $apiOk) {
    Start-Process $UrlPainel
}

if (-not $SemPausa) {
    Write-Host ""
    Write-Host "Tudo rodando em segundo plano! Fechando em 5 segundos..." -ForegroundColor DarkGray
    Start-Sleep -Seconds 5
}
