# Handoff — Nova Conversa: Ajuste do Laboratório (AI Trader)

> **Data de consolidação:** 25/12/2026 · ~12:25 BRT  
> **Pasta do projeto:** `C:\Users\Lucas\.config\freebuff-desktop\local-projects\136541f9-fcc1-4b51-854b-a41c700ff39f`  
> **Repositório GitHub:** `https://github.com/Mac101068/b3-ai-trader.git` (branch `main`)  
> **Python oficial:** `C:\Users\Lucas\AppData\Local\Programs\Python\Python312\python.exe` (NÃO usar venv de outros projetos)  
> **Objetivo da próxima conversa:** **Ajuste do Laboratório** — evoluir e calibrar o `core_engine/auto_calibrador.py`, `backend_api/laboratorio.py`, `scripts/coletor_laboratorio.py` e as regras de saída (`P1`, `P2`, `BE`, `Trailing`, `brick`, `espaco_bricks`) a partir dos dados reais coletados em `dados/laboratorio.csv` e `dados/autocalibrador_log*.jsonl`, decidindo com evidência quais ativos saem de **`SUGERIR`** para **`AUTO`**.

---

## 1. Segurança e Regras Obrigatórias

- **100% contas DEMO — nunca operar conta real:**
  - **Perfil 1 — Forex / Ouro / Índices EUA / BTC (Tickmill):** DEMO `25408677` (`USD`, `HEDGING`).
  - **Perfil 2 — B3 (XP Investimentos):** DEMO `50534540` (`BRL`, `HEDGING`).
- **Segredos protegidos no `.gitignore`:** `.env`, `.env.*` (`!.env.example`), `dados/caminhos/`, `dados/caminhos_b3/`, `dados/historico_pnl_diario*.json`, `dados/autocalibrador_log*.jsonl`, `dados/laboratorio.csv`, `.export_tmp/`, `logs/`, `tools/`.
- **Git:** nunca executar `git push` sem pedido explícito do usuário.
- **Idioma:** responder sempre em **português do Brasil**.

---

## 2. Arquitetura Vigente (2 Perfis Isolados · Mesmo Código · Redis Local Compartilhado)

| Recurso | Perfil 1 — Forex / Ouro / USTEC / BTC (`USD`) | Perfil 2 — B3 (`BRL`) |
|---|---|---|
| **Painel Web** | `http://localhost:8000/forex` | `http://localhost:8001/b3` |
| **Arquivo de ambiente** | `.env` | `.env.b3` |
| **Redis DB / Canais** | `db=0` · `b3:canal:*` | `db=1` · `b3xp:canal:*` |
| **Terminal MT5** | `C:\Program Files\Tickmill MT5 Terminal\terminal64.exe` | `C:\Program Files\MetaTrader 5 Terminal\terminal64.exe` |
| **Script oficial de subida** | `scripts/iniciar_app.ps1` | `scripts/iniciar_b3.ps1` |
| **Histórico PnL Diário** | `dados/historico_pnl_diario.json` | `dados/historico_pnl_diario_b3.json` |
| **Log Auto-Calibrador** | `dados/autocalibrador_log.jsonl` | `dados/autocalibrador_log_b3.jsonl` |
| **CSV do Laboratório** | `dados/laboratorio.csv` (compartilhado via `scripts/coletor_laboratorio.py`) | idem |

**PIDs ativos no momento da consolidação (25/12/2026):**
- **Forex (`:8000`):** Backend `27608` · Ponte `33352` · Executor `24396` · Agente IA `31668`
- **B3 (`:8001`):** Backend `33012` · Ponte `27328` · Executor `33772` · Agente IA `23164`

---

## 3. Consolidação de Tudo que Foi Entregue até 25/12/2026

### A. Auto-Calibrador por Regime de Frequência (NOVO — rodando em `SUGERIR`)
- **Arquivos:**
  - `core_engine/auto_calibrador.py` (novo módulo puro e testável)
  - `core_engine/giro_renko.py` (novo `definir_espaco_dinamico(ativo, espaco)`)
  - `core_engine/executor.py` (loop `monitorar_autocalibrador()` a cada `30 s`, camada de overrides separada da base)
  - `backend_api/main.py` (`GET /api/autocalibrador`, `POST /api/autocalibrador/config` e campo `autocalibrador` em `GET /api/laboratorio`)
  - `frontend_web/index.html` e `frontend_web/app.js` (painel **Auto-Calibrador por Regime de Frequência** na aba **Laboratório**, com botões `OFF | SUGERIR | AUTO`, toggle `Pausar em EXTREMO`, seletor por ativo `Herdar / OFF / SUGERIR / AUTO` e histórico recente)
- **Como funciona:**
  - Mede `atr_ratio` (curto 15 min vs referência 120 min, priorizando telemetria), **tijolos Renko/min** (`freq_ratio` / `freq_score`), `extensao_media_pts`, `conv_alta_pct` / `conv_baixa_pct` e **`spread_ratio`** contra `CUSTO_RT_BPS_POR_ATIVO`.
  - Classifica em **`BAIXA`**, **`NORMAL`**, **`ALTA`** ou **`EXTREMO`** (prioridade de proteção para `spread_ratio >= 2.5×`).
  - **Travas obrigatórias:**
    - Histerese: `180 s` consecutivos para regimes normais; `60 s` para proteção rápida em `EXTREMO`.
    - Cooldown: `600 s` entre ajustes normais por ativo.
    - Piso econômico: `2.5× custo RT` (`MULT_PISO_ECONOMICO`).
    - Tick real B3: `WIN/IND = 5.0`, `WDO/DOL = 0.5`.
    - Bandas duras (clamp) em relação à base manual: `brick [0.65× .. 2.00×]`, `espaço [1.0 .. 4.0]`, `segurança [0.75× .. 1.80×]`.
    - **Separação `base` × `efetivo`:** nunca sobrescreve `b3:config:renko` nem `b3:config:seguranca`. Ao voltar de `AUTO` para `SUGERIR`/`OFF`, restaura imediatamente a base manual.
    - `_autocal_pausados_extremo` é separado de `self.pausados` do operador (nunca conflita com Play/Pause manual).
    - Chaves de segurança alinhadas com `core_engine/seguranca_usd.py`: **`break_even_usd`**, **`trailing_gatilho_usd`**, **`trailing_distancia_usd`**.
- **Validação:** `17/17` testes unitários aprovados (`TOTAL FALHAS: 0`) e validado ao vivo em `:8000` e `:8001`.

### B. Laboratório v1 / Passo 2 & Coletor CSV
- `backend_api/laboratorio.py` (`GET /api/laboratorio`): regras de saída por ativo (4 contratos: 2 / 1 / 1, BE na 2ª parcial), métricas Renko ao vivo a partir de `b3:historico:velas1m` e `b3:estado:telemetria`, e `trailing_sugerido_pts` no `USTEC`.
- `scripts/coletor_laboratorio.py`: converte incrementalmente `dados/caminhos/*.json` e `dados/caminhos_b3/*.json` em `dados/laboratorio.csv` (hoje com **~580 KB** locais, ignorado no git), calculando `mfe_pts`, `mae_pts`, `p1_hit`, `p2_hit`, `be_hit`, `trailing_hit`, `status_regras`, `pnl_regras_pts`.

### C. Boleta ProfitChart (Chart Trading Manual · `magic=0` · 100% DEMO)
- `core_engine/executor.py`: `_enviar_ordem_manual_mt5_sync` (`ORDEM_MANUAL_MT5`, mercado ou pendente Limit/Stop + OCO opcional), `_zerar_manual_ativo_mt5_sync`, `_inverter_manual_ativo_mt5_sync`, `_cancelar_pendentes_manual_mt5_sync`.
- `backend_api/main.py`: `POST /api/mt5/manual/ordem`, `/zerar`, `/inverter`, `/cancelar`.
- `frontend_web/index.html`, `frontend_web/app.css`, `frontend_web/app.js`: painel `#boleta-profitchart`, atalhos de lote por ativo, Bid/Ask/Spread ao vivo, pendentes, OCO, posição manual líquida/PM/PnL, `INVERTER`, `ZERAR MAN`, `CANC. PEND`, lista rolável (`max-h-40 overflow-y-auto`) com `×` individual e sincronização imediata pós-ordem (`boletaPost` chama `atualizarGainsAtivos()` e evento WS `mt5` atualiza a boleta).

### D. Etiquetas ProfitChart + Ordens `MAN` Sempre Visíveis no Gráfico
- `frontend_web/estudos_chart.js`: etiquetas redesenhadas no padrão visual ProfitChart (`21px`, raio `3px`, fonte `Segoe UI 11px`, cap sólido `▲ C` / `▼ V` / `SL` / `TP` / `BE` / `EX`, bloco de PnL verde/vermelho/neutro separado, botão `×` vetorial com confirmação em 2 cliques `FECHAR?` / `REMOVER?` e arraste de `SL`/`TP` preservados).
- `frontend_web/app.js`:
  - Paleta das linhas alinhada ao ProfitChart (`#00b84a`, `#e03131`, `#f59e0b`, `#38bdf8`).
  - Ordens `MANUAL` passam a **sempre** exibir sua própria linha/etiqueta `MAN C/V` no gráfico (com PM, lote, PnL exclusivo das manuais e `×` que fecha só as manuais), mesmo quando há Giro no mesmo lado — sem quebrar o `GIRO+MAN` e o `PARCIAL PM` unificado.
  - Precisão de preços corrigida em `renderizarMt5Posicoes()` usando o ativo de cada linha.
- **Cache-busters atuais (`frontend_web/index.html`):** `/estudos_chart.js?v=20261224a`, `/app.css?v=20261224a`, `/app.js?v=20261224g`.

### E. Otimização Renko v2, Segurança Calibrada por Ativo & Causa Raiz MACD
- `core_engine/seguranca_usd.py`: defaults calibrados por ativo (`PADRAO_SEGURANCA_POR_ATIVO`), `padrao_para_ativo(ativo)` e `normalizar_parametros(item, ativo=sym)`.
- `backend_api/otimizador_renko.py`: custos round-trip reais (`CUSTO_RT_BPS_POR_ATIVO`), grades calibradas por ativo, tick real B3, piso econômico `2.5× custo RT`, `MIN_TRADES=10` e ranking por PnL líquido/DD. Cache `b3:otimizacao:renko:v2` e auto-persistência via `HSETNX` em `b3:config:seguranca`.
- `core_engine/executor.py`: trava `_tickets_fechados_pendentes` e `_fechamento_recente` eliminando re-adoção fantasma (incidente `USDCAD MACD_ZERO #406032544`), deduplicação de `ZERAR`, preservação de `breakeven_ativo`, classificação correta do resultado do stop por `pnl_stop`.
- `frontend_web/app.js` + `estudos_chart.js`: remoção do bloco `3b` fantasma (`MACD_ZERO`) e espelhamento ao vivo de linhas verticais (`vline`) no painel do indicador MACD.
- `mql5_bridge/PonteMacB3.mq5`: lock de instância única por símbolo (`PMB3_LOCK_<SYM>`, `PMB3_HB_<SYM>`), dedup de comandos por ID (`|ID:<id>`, `g_cmdsProcessados[]`) e `LerArquivo()` executado sempre independente do socket TCP.
- `scripts/relatorio_diario.py`: relatório diário consolidado Forex (`US$`) + B3 (`R$`) a partir de `dados/historico_pnl_diario*.json`.

### F. Outros ajustes incluídos nesta consolidação
- `.env.example`: documentadas `EXECUTOR_ABSORCAO_ATIVA=1` e `EXECUTOR_GIRO_MACD_FILTRO=1`.
- `docker-compose.yml`: removido serviço `timescaledb` (Redis roda no host).
- `scripts/iniciar_app.ps1`, `scripts/iniciar_b3.ps1`, `scripts/iniciar_tudo.ps1`, `scripts/iniciar_ponte_oculta.bat`: atualizados e validados.
- `tests/test_executor_helpers.py`: adicionado `test_macd_contrario_bloqueia_lado_oposto_ao_histograma`.

---

## 4. Snapshot Real do Auto-Calibrador (25/12/2026 · Modo `SUGERIR`)

| Perfil | Ativo | Regime | Candidato | ATR / Freq | Spread/RT | Brick Base → Sug. | Espaço Base → Sug. | BE Base → Sug. | TS Base → Sug. |
|---|---|---|---|---|---|---|---|---|---|
| Forex | `AUDCAD` | `NORMAL` | `NORMAL` | `0.994 / 0.994` | `0.29×` | `0.0005 → 0.0005` | `2.0 → 2.0` | `5.0 → 5.0` | `10.0 → 10.0` |
| Forex | `AUDUSD` | `NORMAL` | `NORMAL` | `0.89 / 0.89` | `0.09×` | `0.0 → 0.0` *(definir base!)* | `2.0 → 2.0` | `5.0 → 5.0` | `10.0 → 10.0` |
| Forex | `BTCUSD` | `NORMAL` | `NORMAL` | `0.924 / 0.897` | `0.81×` | `10.0 → 10.0` | `2.0 → 2.0` | `2.5 → 2.5` | `5.0 → 5.0` |
| Forex | `EURUSD` | `BAIXA` | `BAIXA` | `0.694 / 0.694` | `0.21×` | `0.0006 → 0.00048` | `2.0 → 2.0` | `5.0 → 4.25` | `10.0 → 8.5` |
| Forex | `GBPUSD` | `NORMAL` | `NORMAL` | `1.02 / 0.612` | `0.43×` | `0.0008 → 0.0008` | `2.0 → 2.0` | `5.0 → 5.0` | `10.0 → 10.0` |
| Forex | `US500` | `NORMAL` | `NORMAL` | `1.148 / 1.144` | `0.59×` | `0.5 → 0.5` | `2.0 → 2.0` | `2.0 → 2.0` | `4.0 → 4.0` |
| Forex | `USDCAD` | `NORMAL` | `NORMAL` | `1.273 / 1.273` | `0.23×` | `0.0007 → 0.0007` | `2.0 → 2.0` | `5.0 → 5.0` | `10.0 → 10.0` |
| Forex | `USDCHF` | `NORMAL` | `NORMAL` | `0.775 / 0.465` | `0.29×` | `0.0005 → 0.0005` | `2.0 → 2.0` | `5.0 → 5.0` | `10.0 → 10.0` |
| Forex | `USDJPY` | `NORMAL` | `NORMAL` | `1.069 / 1.069` | `0.12×` | `0.09 → 0.09` | `2.0 → 2.0` | `5.0 → 5.0` | `10.0 → 10.0` |
| Forex | `USTEC` | `ALTA` | `ALTA` | `1.334 / 1.535` | `0.48×` | `6.92 → 9.5` | `2.0 → 2.5` | `2.0 → 2.6` | `4.0 → 5.2` |
| Forex | `XAUUSD` | `EXTREMO` | `EXTREMO` | `0.581 / 0.348` | `2.85×` | `3.5 → 6.12` | `2.0 → 3.0` | `4.0 → 6.4` | `8.0 → 12.8` |
| B3 | `WDOF27` | `NORMAL` | `NORMAL` | `1.255 / 0.753` | `0.0×` | `3.0 → 3.0` | `2.0 → 2.0` | `30.0 → 30.0` | `50.0 → 50.0` |
| B3 | `WING27` | `NORMAL` | `NORMAL` | `0.908 / 0.545` | `0.0×` | `75.0 → 75.0` | `2.0 → 2.0` | `20.0 → 20.0` | `35.0 → 35.0` |
| B3 | `WINJ27` | `BAIXA` | `BAIXA` | `0.503 / 0.565` | `1.74×` | `10.0 → 10.0` *(piso econ)* | `2.0 → 2.0` | `20.0 → 17.0` | `35.0 → 29.75` |

---

## 5. Pendências e Pontos de Atenção para "Ajuste do Laboratório"

1. **Definir `brick_base` do `AUDUSD`:** ainda aparece `0.0 → 0.0` no Auto-Calibrador porque não está salvo em `b3:config:renko` nem em `EXECUTOR_GIRO_HEDGE_BRICK_AUDUSD`.
2. **Avaliar `dados/laboratorio.csv` (~580 KB) + `dados/autocalibrador_log*.jsonl`:**
   - Auditar taxa de acerto das regras `P1`, `P2`, `BE`, `Trailing` (`mfe_pts` vs `mae_pts` por ativo).
   - Calibrar especificamente o **trailing do `USTEC`** (atualmente marcado como `a calibrar` acima de `30 pts` no `laboratorio.py`).
   - Revisar a sensibilidade dos thresholds de `classificar_regime()` em `core_engine/auto_calibrador.py` (`atr_ratio`, `freq_score`, `spread_ratio >= 2.5×`) e confirmar os multiplicadores por regime (`PERFIL_REGIME`).
   - Verificar se **mercado fechado** (ex.: `XAUUSD` com `sp/rt=2.85×` no feriado/fim de semana) deve classificar como `FECHADO` em vez de `EXTREMO` para não poluir o histórico de transições.
3. **Alinhar `scripts/coletor_laboratorio.py` × `backend_api/laboratorio.py` × `core_engine/auto_calibrador.py`:**
   - Hoje o Laboratório v1 ainda exibe textos estáticos de `REGRAS_SAIDA` (ex.: `trailing_a_calibrar=True`) e o coletor CSV roda manual — avaliar unificar/agendar atualização incremental do `dados/laboratorio.csv` e exibir métricas agregadas reais (`MFE`, `MAE`, `P1%`, `P2%`, `PnL médio`) direto nos cards da aba Laboratório.
   - Integrar as **transições de regime do Auto-Calibrador** às métricas de PnL por regime (saber exatamente se `ALTA` / `BAIXA` / `EXTREMO` dão vantagem real antes de virar a chave para `AUTO`).
4. **Decidir transição gradual `SUGERIR` → `AUTO`:**
   - Começar ligando `AUTO` apenas em 1–2 ativos líquidos com boa amostra (ex.: `USTEC` ou `EURUSD`) após validar 1–2 pregões inteiros em `SUGERIR`.
   - Confirmar se `Pausar em EXTREMO` deve ficar ligado só em ativos sensíveis a notícia/spread.
5. **Pendências operacionais herdadas:**
   - Reiniciar/recarregar o terminal **MT5 Tickmill** (`PID 12176`, já estava aberto antes da recompilação) se ainda não recarregou o `PonteMacB3.ex5` mais recente.
   - Confirmar se o usuário quer manter ordens `MANUAL` da Boleta entrando no `TP PM` unificado do Giro (comportamento atual) ou totalmente independentes no MT5.
   - Upload **Kaggle v3** (`scripts/rodar_no_kaggle.py --forcar-export`) ainda pendente caso deseje re-otimizar com os dados novos.

---

## 6. Checklist Sugerido para a Nova Conversa ("Ajuste do Laboratório")

1. Carregar e resumir estatísticas reais de `dados/laboratorio.csv` (por ativo, lado, origem: `n`, `MFE`, `MAE`, `P1%`, `P2%`, `BE%`, `Trailing%`, `PnL real vs regras`).
2. Auditar `dados/autocalibrador_log.jsonl` e `dados/autocalibrador_log_b3.jsonl` (quantas transições, falsos positivos de mercado fechado, tempo médio em cada regime).
3. Ajustar `PERFIL_REGIME` e thresholds em `core_engine/auto_calibrador.py` (incluindo eventual estado `FECHADO` / filtro de tick fresco para não confundir mercado fechado com `EXTREMO`).
4. Calibrar `P1`, `P2`, `BE` e `Trailing` por ativo — começando por **`USTEC`**, **`WING27`**, **`WDOF27`** e **`BTCUSD`** — e atualizar `backend_api/laboratorio.py` + `scripts/coletor_laboratorio.py`.
5. Definir `brick_base` do **`AUDUSD`** em `b3:config:renko` / `.env`.
6. Exibir resumo agregado real do `laboratorio.csv` (PnL médio, MFE/MAE, hit-rate P1/P2/TS) dentro dos cards da aba **Laboratório**.
7. Validar com testes unitários + `SUGERIR` ao vivo e então habilitar **`AUTO`** de forma controlada nos ativos aprovados.

---

## 7. Referências Rápidas de Arquivos

| Arquivo | Papel |
|---|---|
| `core_engine/auto_calibrador.py` | Classificador de regime (`BAIXA/NORMAL/ALTA/EXTREMO`), histerese, cooldown, travas e log JSONL |
| `core_engine/executor.py` | Execução DEMO, Boleta manual, BE/TS físico, reconciliação MT5, loop `monitorar_autocalibrador()` |
| `core_engine/giro_renko.py` | Motor Giro Hedge Renko, `definir_bloco()`, `definir_espaco_dinamico()` |
| `core_engine/seguranca_usd.py` | Defaults calibrados (`break_even_usd`, `trailing_gatilho_usd`, `trailing_distancia_usd`) |
| `backend_api/laboratorio.py` | Endpoint `GET /api/laboratorio` e métricas Renko ao vivo |
| `backend_api/otimizador_renko.py` | Otimizador MACD/Renko v2 com custos reais RT e piso `2.5×` |
| `backend_api/main.py` | API FastAPI, WS, `/api/autocalibrador*`, `/api/mt5/manual/*`, `/api/otimizacao/renko` |
| `scripts/coletor_laboratorio.py` | Construtor incremental de `dados/laboratorio.csv` |
| `scripts/relatorio_diario.py` | Relatório diário Forex (`US$`) + B3 (`R$`) |
| `frontend_web/index.html` | UI 7+1 páginas (inclui Laboratório + Auto-Calibrador + Boleta ProfitChart) |
| `frontend_web/app.js` | Lógica do painel, Boleta, etiquetas `MAN` sempre visíveis, Auto-Calibrador |
| `frontend_web/estudos_chart.js` | Estudos, espelhamento MACD e etiquetas estilo ProfitChart |
| `frontend_web/app.css` | Estilos do painel e da Boleta ProfitChart |
| `mql5_bridge/PonteMacB3.mq5` | EA unificado MT5 com lock de instância, dedup por ID e `LerArquivo()` contínuo |
