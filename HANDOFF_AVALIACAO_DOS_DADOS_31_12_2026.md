# Handoff — Nova Conversa: Avaliação dos Dados (31/12/2026)

> **Data de consolidação:** 31/12/2026 · ~08:05 BRT  
> **Pasta do projeto:** `C:\Users\Lucas\.config\freebuff-desktop\local-projects\136541f9-fcc1-4b51-854b-a41c700ff39f`  
> **Repositório GitHub:** `https://github.com/Mac101068/b3-ai-trader.git` (branch `main`)  
> **Python oficial:** `.\venv\Scripts\python.exe` (Python 3.12)  
> **Objetivo da próxima conversa:** **Avaliação dos Dados** — analisar os resultados da nova coleta iniciada em `31/12/2026` após o equilíbrio financeiro dos lotes (~US\$ 20,84 `2/1/1` no Forex), a liberação do MACD 24h (`EXECUTOR_MACD_JANELA_BRT=0`) e as parciais/alvos calibrados por ativo no Laboratório.

---

## 1. Segurança e Contas (100% DEMO · HEDGING)

| Perfil | Corretora | Conta DEMO | Moeda | Modo |
|---|---|---|---|---|
| **Forex / Ouro / Índices EUA / BTC** | Tickmill | `25408677` | `USD` | `HEDGING` |
| **B3 (Mini Índice / Mini Dólar)** | XP Investimentos | `50534540` | `BRL` | `HEDGING` |

- **Ordens Manuais Isoladas:** `EXECUTOR_PARCIAIS_MANUAIS_ATIVO=0` (padrão no `core_engine/executor.py`, `.env` e `.env.b3`). O robô **não** fecha parciais nem move Stop Loss de ordens manuais (`magic = 0`).
- **Correção de concorrência:** adicionado `asyncio.Lock` por ticket (`_executar_parcial_manual_ticket`) para impedir disparo duplicado de P1/P2 quando `EXECUTOR_PARCIAIS_MANUAIS_ATIVO=1`.

---

## 2. Otimizador Automático de Parciais e Alvos (`backend_api/otimizador_parciais.py`)

Implementado replay tick-a-tick sobre os caminhos reais (`dados/caminhos` e `dados/caminhos_b3`) com regra `2/1/1` (`50%` P1 + BE positivo, `25%` P2, `25%` trailing/alvo), cálculo de **Mão Mínima, Média e Máxima** (`calcular_maos_e_projecao`) e endpoints no backend:
- `GET /api/laboratorio/otimizacao-parciais` (aceita `?aplicar=true`)
- `POST /api/laboratorio/aplicar-parciais` (persiste em `b3:config:seguranca` e `b3:config:alvos_lab`)
- Botão **⚡ Calibrar e Aplicar Parciais** na aba **Laboratório**.

---

## 3. Lotes Equilibrados e Métricas Calibradas (Base da Nova Coleta)

Todos os ativos do Forex/CFDs/Cripto foram padronizados para a média financeira de `XAUUSD` (`0.04` -> **US\$ 28,35**) e `BTCUSD` (`0.04` -> **US\$ 13,34**) = **~US\$ 20,84** por operação no ciclo `2/1/1` (múltiplos de `0.04`), aplicados em `.env` (`EXECUTOR_LOTE_<ATIVO>`), `core_engine/executor.py` (`LOTES_PADRAO_POR_ATIVO`), `backend_api/otimizador_parciais.py` (`LOTES_REFERENCIA`) e Redis (`b3:config:seguranca` / `b3:config:alvos_lab`):

| Ativo | Lote Operacional (`Tel` & `MACD`) | P1 (pts) | P2 (pts) | TS Dist (pts) | Alvo (pts) | `break_even_usd` | `trailing_gatilho_usd` | `trailing_distancia_usd` | `alvo_usd` | Ganho `2/1/1` | Stop Ref. |
|---|---|---|---|---|---|---|---|---|---|---|---|
| **`XAUUSD`** | `0.04` | `4.05` | `10.12` | `3.04` | `10.13` | `16.20` | `40.48` | `12.16` | `40.52` | **US\$ 28,35** | -US\$ 32,12 |
| **`BTCUSD`** | `0.04` | `148.2` | `370.5` | `166.72` | `666.9` | `5.93` | `14.82` | `6.67` | `26.68` | **US\$ 13,34** | -US\$ 11,79 |
| **`USTEC`** | `0.28` | `34.2` | `85.5` | `25.65` | `153.9` | `9.58` | `23.94` | `7.18` | `43.09` | **US\$ 21,55** | -US\$ 15,60 |
| **`US500`** | `1.00` | `5.92` | `14.8` | `6.66` | `26.64` | `5.92` | `14.80` | `6.66` | `26.64` | **US\$ 13,32** | -US\$ 10,22 |
| **`AUDCAD`** | `0.40` | `0.00025` | `0.0005` | `0.00022` | `0.0009` | `10.74` | `21.48` | `9.45` | `38.67` | **US\$ 20,41** | -US\$ 21,48 |
| **`AUDUSD`** | `0.56` | `0.00016` | `0.0004` | `0.00018` | `0.00072` | `8.96` | `22.40` | `10.08` | `40.32` | **US\$ 20,16** | -US\$ 22,40 |
| **`USDCAD`** | `0.60` | `0.00026` | `0.00052` | `0.00016` | `0.00094` | `10.82` | `21.63` | `6.66` | `39.11` | **US\$ 20,59** | -US\$ 21,63 |
| **`USDCHF`** | `0.56` | `0.00017` | `0.00027` | `0.00012` | `0.00068` | `10.97` | `17.42` | `7.74` | `43.88` | **US\$ 20,81** | -US\$ 17,42 |
| **`EURUSD`** | `0.76` | `0.00014` | `0.00022` | `0.00007` | `0.00057` | `10.64` | `16.72` | `5.32` | `43.32` | **US\$ 20,33** | -US\$ 16,72 |
| **`GBPUSD`** | `0.76` | `0.00017` | `0.00027` | `0.00012` | `0.00049` | `12.92` | `20.52` | `9.12` | `37.24` | **US\$ 20,90** | -US\$ 20,52 |
| **`USDJPY`** | `0.92` | `0.024` | `0.038` | `0.017` | `0.058` | `13.62` | `21.57` | `9.65` | `32.92` | **US\$ 20,43** | -US\$ 21,57 |
| **`WING27`** *(B3)* | `4.0` ctrs | `100.0` | `160.0` | `50.0` | `290.0` | `80.00` (R\$) | `128.00` (R\$) | `40.00` (R\$) | `232.00` (R\$) | **R\$ 186,00** | -R\$ 128,00 |
| **`WDOF27`** *(B3)* | `4.0` ctrs | `2.0` | `3.0` | `1.5` | `11.5` | `80.00` (R\$) | `120.00` (R\$) | `60.00` (R\$) | `460.00` (R\$) | **R\$ 185,00** | -R\$ 120,00 |

---

## 4. Ajustes da Estratégia MACD (`.env`)

- `EXECUTOR_MACD_JANELA_BRT=0` (liberado 24h; antes bloqueava antes das `08:00 BRT`).
- `EXECUTOR_MACD_ZERO_ATIVOS=GBPUSD,AUDUSD,AUDCAD,USDCAD,USDCHF,USDJPY,USTEC,EURUSD,XAUUSD,BTCUSD,US500` (todos os 11 ativos habilitados).
- `EXECUTOR_MACD_HIST_MIN_BPS=0.20` (entrada mais sensível na virada da linha zero).
- `EXECUTOR_MACD_STOP_TICKS=3` (folga de 3 ticks além do candle do sinal).
- `EXECUTOR_MACD_SAIDA_BARRA_FECHADA=1`, `EXECUTOR_MACD_STOP_ZERO=1`, `EXECUTOR_MACD_ZERO_LOTE=0` (usa `EXECUTOR_LOTE_<ATIVO>`).

---

## 5. Padronização Visual do Painel (`frontend_web/index.html` & `app.js` · `v=20261231f`)

- **Laboratório:** dividido em **Forex/CFDs/Cripto (USD)** e **B3 (BRL)** em linhas recolhíveis (`<details>`) com blocos internos também em linhas horizontais e exibição de `Mão Mín / Méd / Máx`.
- **Telemetria & Camadas:** convertidos para linhas horizontais recolhíveis com botões `Expandir` / `Recolher` e preservação do estado aberto.
- **Otimização Renko:** barra lateral de ativos substituída por dropdown + painel recolhível `Todos os ativos`; canvas Renko ao vivo recolhido por padrão para manter **Segurança em USD** visível.
- **Configuração dos Ativos:** adicionado seletor dropdown `#acfg-select-ativo`, botões `Expandir` / `Recolher` e linhas recolhíveis com dados internos horizontais.

---

## 6. Roteiro para a Próxima Conversa ("Avaliação dos Dados")

1. **Comparar PnL & Win Rate pós-ajuste (`31/12/2026+`)** por estratégia (`MACD_ZERO`, `TELEMETRIA`, `GIRO`) e por ativo usando `scripts/relatorio_diario.py` e `dados/historico_pnl_diario*.json`.
2. **Avaliar eficiência das novas parciais e alvos (`2/1/1`)** via `scripts/coletor_laboratorio.py` e `GET /api/laboratorio/otimizacao-parciais`.
3. **Validar comportamento do MACD 24h (`HIST_MIN_BPS=0.20`, `STOP_TICKS=3`)** especialmente em `USTEC`, `XAUUSD` e `BTCUSD`.
4. **Decidir quais ativos do Auto-Calibrador** avançam de `SUGERIR` para `AUTO`.
