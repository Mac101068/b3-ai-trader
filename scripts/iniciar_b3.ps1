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

# Rotacao de logs: se passar de 10 MB, move para logs\arquivo\ com data e mantem 5 mais recentes
function Rotacionar-Log {
    param(
        [string]$BaseLog,
        [string]$PadraoNome
    )
    $limiteBytes = 10MB
    $pastaArquivo = Join-Path $LogsDir "arquivo"
    New-Item -ItemType Directory -Path $pastaArquivo -Force | Out-Null

    foreach ($arq in @((Join-Path $LogsDir "$BaseLog.log"), (Join-Path $LogsDir "$BaseLog.err.log")) | Where-Object { Test-Path $_ }) {
        $tamanho = (Get-Item $arq).Length
        if ($tamanho -gt $limiteBytes) {
            $data = Get-Date -Format "yyyyMMdd_HHmmss"
            $nomeBase = [System.IO.Path]::GetFileNameWithoutExtension($arq)
            $destino = Join-Path $pastaArquivo "${nomeBase}_${data}.log"
            if (Test-Path $destino) { Remove-Item $destino -Force }
            Move-Item $arq $destino -Force

            # Mantem apenas os 5 mais recentes de cada nome-base
            $antigos = Get-ChildItem "$pastaArquivo" | Where-Object { $_.Name -like "${nomeBase}_*" } | Sort-Object LastWriteTime -Descending | Select-Object -Skip 5
            foreach ($a in $antigos) { Remove-Item $a.FullName -Force }
        }
    }
}

# Helper para iniciar cada servico via WMI Win32_Process.Create:
# nasce desvinculado do terminal/Job Object (sobrevive apos fechar a janela)
# e com ShowWindow = 0 (oculto, sem poluir a barra de tarefas).
function Iniciar-ServicoB3 {
    param(
        [string]$Nome,
        [string]$LogBase,
        [string]$ArgsLinha
    )
    # Rotacao antes de iniciar
    Rotacionar-Log -BaseLog $LogBase
    $outLog = Join-Path $LogsDir "$LogBase.log"
    $errLog = Join-Path $LogsDir "$LogBase.err.log"
    if (Test-Path $outLog) { Remove-Item $outLog -Force -ErrorAction SilentlyContinue }
    if (Test-Path $errLog) { Remove-Item $errLog -Force -ErrorAction SilentlyContinue }

    # Record existing Python PIDs before starting
    $pidsBefore = @(Get-Process -Name "python" -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Id)

    $cfg = New-CimInstance -ClassName Win32_ProcessStartup -Property @{ ShowWindow = [uint16]0 } -ClientOnly
    # Aspas externas: o cmd /c tira a primeira e a ultima aspa quando o comando comeca com aspas.
    # Sem o par externo, o cmd quebra o comando e o Python nem nasce (morre sem gerar log).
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

    # Wait for a new Python process to appear (up to 5 seconds)
    $pyPid = $null
    for ($i = 0; $i -lt 50; $i++) {
        Start-Sleep -Milliseconds 100
        $pidsAfter = @(Get-Process -Name "python" -ErrorAction SilentlyContinue | Select-Object -ExpandProperty Id)
        $newPids = $pidsAfter | Where-Object { $_ -notin $pidsBefore }
        if ($newPids) {
            $pyPid = @($newPids)[0]
            break
        }
    }

    # Fallback to cmd.exe PID if no new Python process found
    if ($null -eq $pyPid) {
        $pyPid = $cmdPid
    }

    return [pscustomobject]@{ Id = $pyPid; WrapperId = $cmdPid }
}

# Confere se o servico esta vivo: primeiro pelo PID registrado;
# se o PID nao confere, procura pela linha de comando do Python (perfil B3 = com .env.b3).
function Test-ServicoAtivo {
    param(
        [int]$Id,
        [string]$Padrao,
        [switch]$PerfilB3
    )
    if ($Id -gt 0) {
        $proc = Get-Process -Id $Id -ErrorAction SilentlyContinue
        if ($proc -and ($proc.ProcessName -like "python*")) { return $Id }
    }
    $procs = Get-CimInstance Win32_Process -Filter "Name like 'python%'" -ErrorAction SilentlyContinue
    foreach ($p in $procs) {
        $cmd = [string]$p.CommandLine
        if (-not $cmd) { continue }
        $ehB3 = $cmd -match "\.env\.b3"
        if ($PerfilB3 -and -not $ehB3) { continue }
        if (-not $PerfilB3 -and $ehB3) { continue }
        if ($cmd -match $Padrao) { return [int]$p.ProcessId }
    }
    return 0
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
$falhasB3 = 0

$redisEscutando = [bool](Get-NetTCPConnection -LocalPort 6379 -State Listen -ErrorAction SilentlyContinue)
if ($redisEscutando) {
    Write-Host "  [OK]   Redis Local  (127.0.0.1:6379 · DB 1)" -ForegroundColor Green
} else {
    $falhasB3++
    Write-Host "  [ERRO] Redis Local nao escuta na porta 6379" -ForegroundColor Red
}

$mapaB3 = @(
    @{ Nome = "Backend B3  "; Id = $pBackend.Id; Log = "backend_b3"; Padrao = "uvicorn.*main:app.*--port\s+8001" }
    @{ Nome = "Ponte B3    "; Id = $pPonte.Id; Log = "ponte_b3"; Padrao = "ponte_macos\.py" }
    @{ Nome = "Executor B3 "; Id = $pExecutor.Id; Log = "executor_b3"; Padrao = "executor\.py" }
    @{ Nome = "Agente IA B3"; Id = $pIa.Id; Log = "agente_ia_b3"; Padrao = "cam3_gemini_agent\.py" }
)

foreach ($item in $mapaB3) {
    $pidVivo = Test-ServicoAtivo -Id $item.Id -Padrao $item.Padrao -PerfilB3
    if ($pidVivo -gt 0) {
        Write-Host ("  [OK]   {0} (PID {1})" -f $item.Nome, $pidVivo) -ForegroundColor Green
    } else {
        $falhasB3++
        Write-Host ("  [ERRO] {0} encerrou! Veja logs\{1}.err.log" -f $item.Nome, $item.Log) -ForegroundColor Red
        $errPath = Join-Path $LogsDir "$($item.Log).err.log"
        if (Test-Path $errPath) {
            Get-Content $errPath -Tail 5 | ForEach-Object { Write-Host "         $_" -ForegroundColor DarkRed }
        }
    }
}

if ($apiOk) {
    Write-Host "  [OK]   Painel B3 respondendo em $UrlPainel" -ForegroundColor Green
} else {
    $falhasB3++
    Write-Host "  [ERRO] API B3 nao respondeu em $UrlStatus" -ForegroundColor Red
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