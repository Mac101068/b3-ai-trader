param(
    [ValidateSet("Forex", "B3", "Ambos")]
    [string]$Modo,
    [switch]$SemPausa,
    [switch]$NaoAbrirNavegador
)

$ErrorActionPreference = "Stop"
$Host.UI.RawUI.WindowTitle = "B3 AI Trader - Iniciar Perfis"

$Projeto = Split-Path -Parent $PSScriptRoot
$ScriptsDir = $PSScriptRoot
$IniciarApp = Join-Path $ScriptsDir "iniciar_app.ps1"
$IniciarB3 = Join-Path $ScriptsDir "iniciar_b3.ps1"
$Mt5B3Exe = "C:\Program Files\MetaTrader 5 Terminal\terminal64.exe"
$UrlForex = "http://localhost:8000/forex"
$UrlB3 = "http://localhost:8001/b3"

if (-not $Modo) {
    Write-Host "============================================================" -ForegroundColor Cyan
    Write-Host "  B3 AI Trader - Escolha o modo de inicio" -ForegroundColor Cyan
    Write-Host "============================================================" -ForegroundColor Cyan
    Write-Host "  1 - Forex  (Tickmill MT5 - porta 8000)" -ForegroundColor White
    Write-Host "  2 - B3     (XP MT5 - WIN/WDO - porta 8001)" -ForegroundColor White
    Write-Host "  3 - Ambos  (Forex + B3)" -ForegroundColor White
    $escolha = Read-Host "Digite o modo [1/2/3]"
    switch (("" + $escolha).Trim()) {
        "1" { $Modo = "Forex" }
        "2" { $Modo = "B3" }
        "3" { $Modo = "Ambos" }
        default {
            Write-Host "[ERRO] Opcao invalida. Use 1, 2 ou 3." -ForegroundColor Red
            exit 1
        }
    }
}

Write-Host ""
Write-Host "[..] Modo selecionado: $Modo" -ForegroundColor Green

$paineis = @()

if ($Modo -eq "Forex" -or $Modo -eq "Ambos") {
    Write-Host ""
    Write-Host "[FOREX] Iniciando perfil Forex (Tickmill)..." -ForegroundColor Cyan
    $global:LASTEXITCODE = 0
    & $IniciarApp -NaoAbrirNavegador -SemPausa
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[ERRO] Falha ao iniciar o perfil Forex (codigo $LASTEXITCODE)." -ForegroundColor Red
    } else {
        $paineis += $UrlForex
    }
}

if ($Modo -eq "B3" -or $Modo -eq "Ambos") {
    # Abre o MT5 da XP se ainda nao estiver aberto.
    # O iniciar_b3.ps1 tambem verifica, mas assim o terminal ja aquece antes da ponte.
    $xpAberto = Get-CimInstance Win32_Process -Filter "Name = 'terminal64.exe'" -ErrorAction SilentlyContinue |
        Where-Object { $_.ExecutablePath -and ($_.ExecutablePath -ieq $Mt5B3Exe) }
    if ($xpAberto) {
        Write-Host "[OK] MT5 da XP (B3) ja esta aberto (PID $($xpAberto[0].ProcessId))." -ForegroundColor Green
    } elseif (Test-Path $Mt5B3Exe) {
        Write-Host "[..] Abrindo MT5 da XP (B3)..." -ForegroundColor Yellow
        Start-Process -FilePath $Mt5B3Exe
        Start-Sleep -Seconds 3
        Write-Host "[OK] MT5 da XP (B3) iniciado (confira a conta DEMO e o EA PonteMacB3)." -ForegroundColor Green
    } else {
        Write-Host "[AVISO] MT5 da XP nao foi encontrado em $Mt5B3Exe" -ForegroundColor Yellow
    }
    Write-Host ""
    Write-Host "[B3] Iniciando perfil B3 (WIN/WDO)..." -ForegroundColor Cyan
    $global:LASTEXITCODE = 0
    & $IniciarB3 -NaoAbrirNavegador -SemPausa
    if ($LASTEXITCODE -ne 0) {
        Write-Host "[ERRO] Falha ao iniciar o perfil B3 (codigo $LASTEXITCODE)." -ForegroundColor Red
    } else {
        $paineis += $UrlB3
    }
}

if (-not $NaoAbrirNavegador) {
    foreach ($url in $paineis) {
        Write-Host "[..] Abrindo painel: $url" -ForegroundColor Green
        Start-Process $url
    }
}

if ($paineis.Count -gt 0) {
    Write-Host ""
    Write-Host "[OK] Perfis iniciados. Paineis: $($paineis -join ', ')" -ForegroundColor Green
} else {
    Write-Host ""
    Write-Host "[ERRO] Nenhum perfil foi iniciado. Confira os logs em $Projeto\logs" -ForegroundColor Red
}

if (-not $SemPausa) {
    Write-Host ""
    Read-Host "Pressione Enter para fechar"
}
