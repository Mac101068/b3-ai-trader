# Auditoria da Eficiência & Estratégia `TENDENCIA_NOVA` (31/12/2026)

> **Data de consolidação:** 31/12/2026 · ~20:20 BRT  
> **Projeto:** B3 AI Trader (`https://github.com/Mac101068/b3-ai-trader.git` · branch `main`)  
> **Objetivo da próxima sessão:** Acompanhar o impacto dos ajustes no Win Rate (romper o teto de ~63,5% e aproximar do padrão manual de `84,8%–88,0%`) na reabertura do mercado.

---

## 1. Diagnóstico Base (31/12/2026)

Comparativo consolidado em `dados/historico_pnl_diario.json` (Tickmill DEMO `25408677`):

| Data | Origem | Fechados | Win Rate | Realizado | Comissão | Líquido |
|---|---|---:|---:|---:|---:|---:|
| **29/12** | `MANUAL` | `224` | **`84,8%`** | `+US$ 765,85` | `-US$ 6,90` | **`+US$ 758,95`** |
| **30/12** | `MANUAL` | `342` | **`88,0%`** | `+US$ 1.703,57` | `-US$ 13,20` | **`+US$ 1.690,37`** |
| **31/12** | `GIRO` | `1.391` | `60,7%` | `-US$ 473,42` | `-US$ 220,02` | `-US$ 693,44` |
| **31/12** | `MACD` | `270` | `60,0%` | `-US$ 165,91` | `-US$ 87,90` | `-US$ 253,81` |
| **31/12** | Total Forex | `2.090` | `62,6%` | `-US$ 14.755,27` | `-US$ 313,92` | `-US$ 15.069,19` |

### Principais Gargalos Identificados
1. **`GIRO` em `STRADDLE=1` e operando em `NEUTRO`:** abria pernas dos dois lados na lateralidade, acumulando stops e comissões em pares de menor eficiência (`AUDCAD 53,1%`, `GBPUSD 56,2%`, `USDCAD 56,3%`).
2. **Virada ZigZag lenta (`8.0 × brick` + exigência de rompimento do topo/fundo anterior):** causava atraso de 15–30 bricks nas reversões.
3. **Exaustão silenciada:** `detectar_absorcao()` bloqueava sinais contra a tendência M1 e contra o MACD antes do cruzamento.
4. **Desalinhamento do Redis (`b3:executor:giro` e `b3:config:renko`):** bricks antigos e `straddle=True` permaneciam salvos no Redis quando havia posições abertas.

---

## 2. Nova Estratégia `TENDENCIA_NOVA` (`core_engine/tendencia_nova.py` & `core_engine/executor.py`)

- **Isolamento completo no MT5:** opera em paralelo ao `MACD_ZERO` e ao `GIRO` usando `MAGIC_TENDENCIA_NOVA = 20600000` (`comment="TendenciaNova"`) e estado persistido no Redis em `b3:executor:tendencia_nova`.
- **Entrada:**
  - Confirmação estrutural ZigZag (`4.0 × brick`, com reversão imediata `reversao_perna_alta` / `reversao_perna_baixa`) com filtro leve de momentum (`_macd_contrario`), **OU**
  - **Exaustão + `2.0 × brick`** (`confirmar_reversao_por_exaustao`), capturando o início da reversão antes do cruzamento do MACD.
- **Condução (`sem_alvo=True`):**
  - **Stop inicial estrutural:** ancorado no último pivô ZigZag (`±1.0 × brick`, entre `2` e `15` bricks).
  - **Parcial leve + Break-Even:** fecha `50%` ao atingir `+3.0 × brick` (respeitando `volume_step`/`volume_min` no MT5) e move o stop para `+0.2 × brick`.
  - **Trailing estrutural por pivôs:** avança o stop físico via `_modificar_stop_ticket_mt5_sync` a cada novo fundo ascendente / topo descendente.
  - **Aperto e saída na reversão:** exaustão contrária aperta o stop para `1.5 × brick` (`aperto_exaustao`); confirmação de `2.0 × brick` (`EXAUSTAO_REVERSAO`) ou virada ZigZag (`REVERSAO_MACRO`) encerra imediatamente.
- **Variáveis (`.env` / `.env.b3`):** `EXECUTOR_TENDENCIA_NOVA_ATIVA=1`, `EXECUTOR_TENDENCIA_NOVA_PARCIAL_FRACAO=0.50`, `EXECUTOR_TENDENCIA_NOVA_PARCIAL_BRICKS=3.0`, `EXECUTOR_TENDENCIA_NOVA_MARGEM_STOP_BRICKS=1.0`, `EXECUTOR_TENDENCIA_NOVA_EXAUSTAO=1`, `EXECUTOR_TENDENCIA_NOVA_EXAUSTAO_BRICKS=2.0`.

---

## 3. Agilidade do ZigZag & Reativação da Exaustão

- **`core_engine/tendencia_macro.py` & `.env`:** `EXECUTOR_PERNA_MAIOR_BRICKS` reduzido de `8.0` para **`4.0`** e adicionada confirmação imediata de reversão (`reversao_perna_alta` / `reversao_perna_baixa`) ao deslocar `>= limiar` a partir do extremo.
- **`core_engine/ponte_macos.py`:** extraído `_avaliar_fluxo_extremo()` e criado `detectar_exaustao()`, emitindo `"exaustao"` no payload sem bloqueio por MACD ou tendência M1.

---

## 4. Calibração da Telemetria & Giro Renko por Ativo

### Telemetria por Ativo e Frequência (`core_engine/ponte_macos.py`)
- `JANELA_TICKS` ampliada para `600` e criada `PERFIL_TELEMETRIA_ATIVO` + `_perfil_telemetria(ativo, janela)`:
  - **Alta frequência/volatilidade** (`USTEC`, `BTCUSD`, `XAUUSD`, `WING27`): base `55–60` ticks, `limiar_vol=1.35`, `limiar_amp=16.0–22.0 bps`.
  - **Média frequência** (`US500`, `EURUSD`, `GBPUSD`, `USDJPY`): base `35–40` ticks, `limiar_vol=1.30`, `limiar_amp=9.0–11.0 bps`.
  - **Menor frequência** (`AUDUSD`, `AUDCAD`, `USDCAD`, `USDCHF`, `WDOF27`): base `22–28` ticks, `limiar_vol=1.25`, `limiar_amp=7.0–8.0 bps`.
- Adaptação dinâmica por `ticks_por_seg` (~`6s` de fluxo recente e ~`15s` de tendência local), publicada em `ticks_por_seg` e `janela_agressao_ticks`.

### Giro Renko (`core_engine/giro_renko.py` & `.env` & Redis)
- **Trava em `NEUTRO`:** `EXECUTOR_GIRO_BLOQUEAR_NEUTRO=1` impede novas aberturas do Giro quando `tendencia_macro` está `NEUTRO`.
- **`STRADDLE=0`** em todos os ativos FX/Ouro/Índices/Cripto.
- **Poda dos piores pares:** `AUDCAD`, `GBPUSD` e `USDCAD` removidos de `EXECUTOR_GIRO_ATIVOS`; `EXECUTOR_MACD_ZERO_ATIVOS` focado em `BTCUSD,AUDUSD,USTEC,XAUUSD`.
- **`BTCUSD` recalibrado:** `EXECUTOR_GIRO_HEDGE_BRICK_BTCUSD=60.0` e `EXECUTOR_GIRO_HEDGE_GAIN_BTCUSD=60.0`.
- **Sincronização `_garantir_hedge` / `carregar`:** `brick`, `gain` e `straddle` passam a sincronizar imediatamente com o `.env`, alinhando `b3:executor:giro` e `b3:config:renko` no Redis.

---

## 5. Correções de Estabilidade & Painel (`core_engine/executor.py` & `frontend_web/app.js`)

- Corrigido `pos_mae.get("lado")` em `_processar_giro` para suportar `PosicaoSimulada` (`getattr`).
- Corrigido `ExecutorSimulado._normalizar_volume_mt5` em `_enviar_ordem_tendencia_mt5_sync`.
- Adicionada chave `"TENDENCIA_NOVA"` em `por_origem` e `por_ativo` de `_resumir_deals_do_dia` (evitando `KeyError` que travava `_sync_pos_bg` após ordens manuais).
- `aplicarSnapshot()` em `frontend_web/app.js` agora sempre carrega `mt5Dados`, desenha ordens MT5 no gráfico (com prefixo `TEND` separado do `GIRO`) e exibe `ag:<janela_agressao_ticks> · <ticks_por_seg>/s` + badge de `EXAUSTÃO` nos cards.

---

## 6. Checklist para a Próxima Auditoria (Reabertura do Mercado)
1. Conferir `dados/tendencia_nova_operacoes.jsonl` e `por_origem["TENDENCIA_NOVA"]` em `dados/historico_pnl_diario.json`.
2. Comparar o novo Win Rate de `GIRO` (sem `STRADDLE`, sem `NEUTRO`, sem `AUDCAD/GBPUSD/USDCAD`) e `MACD` contra a linha de base de `60%`.
3. Verificar frequência de disparo de `exaustao` e acerto das entradas `EXAUSTAO_REVERSAO` (`2 × brick`).
