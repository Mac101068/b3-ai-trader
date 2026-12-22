param(
    [switch]$NaoAbrirNavegador,
    [switch]$SemPausa
)

$ErrorActionPreference = "Stop"
$Host.UI.RawUI.WindowTitle = "B3 AI Trader - Inicializacao Unificada"

$Projeto = Split-Path -Parent $PSScriptRoot
$EnvFile = Join-Path $Projeto ".env"
$BackendDir = Join-Path $Projeto "backend_api"
$LogsDir = Join-Path $Projeto "logs"
$RedisDataDir = Join-Path $LogsDir "redis_data"
$RedisDir = Join-Path $Projeto "tools\redis"
$RedisExe = Join-Path $RedisDir "redis-server.exe"
$RedisCli = Join-Path $RedisDir "redis-cli.exe"
$RedisConf = Join-Path $RedisDir "redis-local.conf"
$PidsFile = Join-Path $LogsDir "pids.json"
$PararScript = Join-Path $PSScriptRoot "parar_app.ps1"
$Mt5Exe = "C:\Program Files\Tickmill MT5 Terminal\terminal64.exe"
$UrlPainel = "http://localhost:8000/forex"
$UrlStatus = "http://127.0.0.1:8000/api/status"

$Python = "C:\Users\Lucas\AppData\Local\Programs\Python\Python312\python.exe"
if (-not (Test-Path $Python)) {
    $cmdPy = Get-Command python -ErrorAction SilentlyContinue
    if ($cmdPy) { $Python = $cmdPy.Source } else { throw "Python nao encontrado." }
}

if (-not (Test-Path $EnvFile)) {
    throw "Arquivo .env nao encontrado em $EnvFile"
}

New-Item -ItemType Directory -Path $LogsDir -Force | Out-Null
New-Item -ItemType Directory -Path $RedisDataDir -Force | Out-Null

# Carrega conta demo do .env apenas para exibir no resumo
$contaDemo = "?"
foreach ($linha in Get-Content $EnvFile) {
    if ($linha -match "^\s*EXECUTOR_CONTA_DEMO\s*=\s*(.+)$") {
        $contaDemo = $Matches[1].Trim()
    }
}

Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  B3 AI Trader - Inicializacao Unificada (4 instancias)" -ForegroundColor Cyan
Write-Host "============================================================" -ForegroundColor Cyan
Write-Host "  Projeto   : $Projeto" -ForegroundColor DarkGray
Write-Host "  Conta alvo: $contaDemo (DEMO)" -ForegroundColor DarkGray
Write-Host "  Logs      : $LogsDir" -ForegroundColor DarkGray
Write-Host ""

# 1. Verifica/abre MetaTrader 5 (Tickmill) - confere o caminho para nao confundir com o MT5 da XP (B3)
$terminais = Get-CimInstance Win32_Process -Filter "Name = 'terminal64.exe'" -ErrorAction SilentlyContinue
$mt5Rodando = $terminais | Where-Object { $_.ExecutablePath -and ($_.ExecutablePath -ieq $Mt5Exe) }
$mt5XpAberto = $terminais | Where-Object { $_.ExecutablePath -and ($_.ExecutablePath -ine $Mt5Exe) }
if ($mt5Rodando) {
    Write-Host "[OK] MetaTrader 5 Tickmill ja esta aberto (PID $($mt5Rodando[0].ProcessId))." -ForegroundColor Green
} elseif (Test-Path $Mt5Exe) {
    if ($mt5XpAberto) {
        Write-Host "[INFO] MT5 da XP (B3) esta aberto; abrindo tambem o MT5 Tickmill." -ForegroundColor DarkGray
    }
    Write-Host "[..] Abrindo Tickmill MetaTrader 5..." -ForegroundColor Yellow
    Start-Process -FilePath $Mt5Exe
    Start-Sleep -Seconds 2
    Write-Host "[OK] MetaTrader 5 Tickmill iniciado (confira a conta DEMO $contaDemo e o EA PonteMacB3)." -ForegroundColor Green
} else {
    Write-Host "[AVISO] MetaTrader 5 Tickmill nao esta aberto e nao foi encontrado em $Mt5Exe" -ForegroundColor Yellow
}

# 2. Encerra instancias antigas/duplicadas antes de subir limpo
Write-Host "[..] Limpando instancias anteriores..." -ForegroundColor Yellow
& $PararScript -Silencioso

# 2b. Sobe Redis local nativo leve (ou reutiliza se o perfil B3 ja subiu)
$pRedisId = 0
$redisJaRodando = $false
if (Test-Path $RedisCli) {
    try {
        $pongExist = & $RedisCli -h 127.0.0.1 -p 6379 ping 2>$null
        if ($pongExist -match "PONG") { $redisJaRodando = $true }
    } catch {}
}
if ($redisJaRodando) {
    $rp = Get-Process -Name "redis-server" -ErrorAction SilentlyContinue | Select-Object -First 1
    if ($rp) { $pRedisId = [int]$rp.Id }
    Write-Host "[OK] Redis local ja ativo (PID $pRedisId, compartilhado com perfil B3)." -ForegroundColor Green
} elseif (Test-Path $RedisExe) {
    Write-Host "[0/4] Iniciando Redis local leve (127.0.0.1:6379)..." -ForegroundColor White
    $cfgWin = New-CimInstance -ClassName Win32_ProcessStartup -Property @{ ShowWindow = [uint16]0 } -ClientOnly
    $redisLog = Join-Path $LogsDir "redis.log"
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
    $redisOk = $false
    for ($i = 0; $i -lt 25; $i++) {
        Start-Sleep -Milliseconds 200
        try {
            $pong = & $RedisCli -h 127.0.0.1 -p 6379 ping 2>$null
            if ($pong -match "PONG") { $redisOk = $true; break }
        } catch {}
    }
    if (-not $redisOk) {
        throw "Redis local nao respondeu PONG na porta 6379"
    }
    Write-Host "[OK] Redis local pronto (PID $pRedisId, < 1ms, ilimitado)." -ForegroundColor Green
}

# Helper para iniciar cada servico via WMI Win32_Process.Create:
# nasce desvinculado do terminal/Job Object (sobrevive apos fechar a janela)
# e com ShowWindow = 0 (oculto, sem poluir a barra de tarefas).
function Iniciar-Servico {
    param(
        [string]$Nome,
        [string]$LogBase,
        [string]$ArgsLinha
    )
    $outLog = Join-Path $LogsDir "$LogBase.log"
    $errLog = Join-Path $LogsDir "$LogBase.err.log"
    if (Test-Path $outLog) { Remove-Item $outLog -Force -ErrorAction SilentlyContinue }
    if (Test-Path $errLog) { Remove-Item $errLog -Force -ErrorAction SilentlyContinue }

    $startup = (Get-CimClass Win32_ProcessStartup).CimClassProperties
    $cfg = New-CimInstance -ClassName Win32_ProcessStartup -Property @{ ShowWindow = [uint16]0 } -ClientOnly
    $cmdLine = "cmd.exe /d /c `"`"$Python`" $ArgsLinha > `"$outLog`" 2> `"$errLog`"`""

    $res = Invoke-CimMethod -ClassName Win32_Process -MethodName Create -Arguments @{
        CommandLine               = $cmdLine
        CurrentDirectory          = $Projeto
        ProcessStartupInformation = $cfg
    }
    if ($res.ReturnValue -ne 0) {
        throw "Falha ao iniciar $Nome (Win32_Process.Create ReturnValue=$($res.ReturnValue))"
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

Write-Host "[1/4] Iniciando Backend Web + Painel..." -ForegroundColor White
$pBackend = Iniciar-Servico -Nome "backend" -LogBase "backend" -ArgsLinha "-m uvicorn main:app --app-dir `"$BackendDir`" --env-file `"$EnvFile`" --host 127.0.0.1 --port 8000"

Write-Host "[2/4] Iniciando Ponte MT5 (telemetria)..." -ForegroundColor White
$pPonte = Iniciar-Servico -Nome "ponte" -LogBase "ponte" -ArgsLinha "-u core_engine\ponte_macos.py"

Write-Host "[3/4] Iniciando Executor (ordens DEMO / Giro Renko)..." -ForegroundColor White
$pExecutor = Iniciar-Servico -Nome "executor" -LogBase "executor" -ArgsLinha "-u core_engine\executor.py"

Write-Host "[4/4] Iniciando Agente IA (Camada 3)..." -ForegroundColor White
$pIa = Iniciar-Servico -Nome "agente_ia" -LogBase "agente_ia" -ArgsLinha "-u core_engine\cam3_gemini_agent.py"

# Salva PIDs para o script de parada
$pids = [ordered]@{
    redis     = $pRedisId
    backend   = $pBackend.Id
    ponte     = $pPonte.Id
    executor  = $pExecutor.Id
    agente_ia = $pIa.Id
}
$pids | ConvertTo-Json | Set-Content -Path $PidsFile -Encoding UTF8

# 3. Aguarda a API responder 200 OK antes de abrir o navegador
Write-Host ""
Write-Host "[..] Aguardando servidor web responder em $UrlStatus ..." -ForegroundColor Yellow
$apiOk = $false
for ($i = 0; $i -lt 50; $i++) {
    Start-Sleep -Milliseconds 500
    try {
        $resp = Invoke-WebRequest -UseBasicParsing -Uri "$UrlStatus" -TimeoutSec 2
        if ($resp.StatusCode -eq 200) {
            $apiOk = $true
            break
        }
    } catch {}
}

# 4. Verifica saude de todos os 4 processos
Write-Host ""
Write-Host "------------------- RESUMO DAS INSTANCIAS ------------------" -ForegroundColor Cyan
$falhas = 0
$mapa = @(
    @{ Nome = "Redis Local"; Id = $pRedisId; Log = "redis" },
    @{ Nome = "Backend Web"; Id = $pBackend.Id; Log = "backend" },
    @{ Nome = "Ponte MT5  "; Id = $pPonte.Id; Log = "ponte" },
    @{ Nome = "Executor   "; Id = $pExecutor.Id; Log = "executor" },
    @{ Nome = "Agente IA  "; Id = $pIa.Id; Log = "agente_ia" }
)

foreach ($item in $mapa) {
    $vivo = Get-Process -Id $item.Id -ErrorAction SilentlyContinue
    if ($vivo) {
        Write-Host ("  [OK]   {0}  (PID {1})" -f $item.Nome, $item.Id) -ForegroundColor Green
    } else {
        $falhas++
        Write-Host ("  [ERRO] {0}  encerrou! Veja logs\{1}.err.log" -f $item.Nome, $item.Log) -ForegroundColor Red
        $errPath = Join-Path $LogsDir "$($item.Log).err.log"
        if (Test-Path $errPath) {
            Get-Content $errPath -Tail 5 | ForEach-Object { Write-Host "         $_" -ForegroundColor DarkRed }
        }
    }
}

if ($apiOk) {
    Write-Host "  [OK]   API + Redis respondendo em $UrlPainel" -ForegroundColor Green
} else {
    $falhas++
    Write-Host "  [ERRO] API nao respondeu a tempo em $UrlPainel/api/status" -ForegroundColor Red
}
Write-Host "------------------------------------------------------------" -ForegroundColor Cyan

if ($apiOk -and -not $NaoAbrirNavegador) {
    Write-Host ""
    Write-Host "Abrindo painel no navegador: $UrlPainel" -ForegroundColor Green
    Start-Process $UrlPainel
}

Write-Host ""
if ($falhas -eq 0) {
    Write-Host "Tudo rodando em segundo plano! Pode fechar esta janela." -ForegroundColor Green
    if (-not $SemPausa) {
        Write-Host "Fechando automaticamente em 5 segundos..." -ForegroundColor DarkGray
        Start-Sleep -Seconds 5
    }
} else {
    Write-Host "Houve $falhas erro(s). Confira as mensagens acima ou a pasta logs\." -ForegroundColor Red
    if (-not $SemPausa) {
        Read-Host "Pressione Enter para fechar"
    }
    exit 1
}
