# Handoff — Nova Conversa: Consolidação Pós-Pregão & Kaggle v2 (AI Trader)

> **Data do ponto de partida:** 17/12/2026 · 16:50 BRT  
> **Pasta do projeto:** `C:\Users\Lucas\.config\freebuff-desktop\local-projects\136541f9-fcc1-4b51-854b-a41c700ff39f`  
> **Python do projeto:** `C:\Users\Lucas\AppData\Local\Programs\Python\Python312\python.exe` (NÃO usar venv de outros projetos)  
> **Objetivo da próxima conversa:** evoluir o notebook do Kaggle para otimizar **B3 + Forex pós-calibração** separadamente, acompanhar o 1º pregão inteiro com `5×5` + espaçamento `2× brick` + `TP PM` + Book DOM real desde as `09:05 BRT`, e decidir sobre filtro/ajuste de `USDJPY`/`USDCHF`/`USDCAD` e proteção de cauda no `WDOF27`.

---

## 1. Segurança e Regras Obrigatórias
- **Contas alvo 100% DEMO — nunca operar conta real:**
  - **Forex & Ouro (Tickmill):** conta DEMO `25408677` (`USD`, `HEDGING`).
  - **B3 (XP Investimentos):** conta DEMO `50534540` (`XPMT5-DEMO`, `BRL`, `HEDGING`).
- **Segredos:** `.env` e `.env.b3` estão no `.gitignore` (assim como `.export_tmp/` e `dados/historico_pnl_diario*.json`). Nunca imprimir nem commitar tokens (`KAGGLE_API_TOKEN`) ou credenciais.
- **Git:** `origin` = `https://github.com/Mac101068/b3-ai-trader.git` (branch `main`). Nunca dar `git push` sem pedido explícito.
- **Idioma:** responder sempre em português do Brasil.

---

## 2. Arquitetura Vigente (2 Perfis Isolados · Mesmo Código · Mesmo Redis Local)

| Recurso | Perfil 1 — Forex & Ouro | Perfil 2 — B3 (`WING27` / `WDOF27`) |
|---|---|---|
| **Painel Web** | `http://localhost:8000/forex` | `http://localhost:8001/b3` |
| **Ambiente** | `.env` | `.env.b3` |
| **Redis DB / Canais** | `db=0` · `b3:canal:*` | `db=1` · `b3xp:canal:*` |
| **Terminal MT5** | `C:\Program Files\Tickmill MT5 Terminal\terminal64.exe` | `C:\Program Files\MetaTrader 5 Terminal\terminal64.exe` |
| **Pasta MQL5\Files** | `...\29E91DA909EB4475AB204481D1C2CE7D\MQL5\Files` | `...\FB9A56D617EDDDFE29EE54EBEFFE96C1\MQL5\Files` |
| **Execução MT5** | DEMO ativa (`EXECUTOR_ENVIAR_MT5=1`) | DEMO ativa (`EXECUTOR_ENVIAR_MT5=1`) |
| **Telemetria (BE + TS físico)** | FX: BE `+10→+3 bps` / TS `+12` dist `5 bps` · XAU: BE `+15→+5 bps` / TS `+20` dist `8 bps` | WIN: BE `+100→+50 pts` / TS `+120` dist `40 pts` · WDO: BE `+4→+2 pts` / TS `+5` dist `2 pts` |
| **Giro Hedge Renko** | Ativo em **`XAUUSD`, `GBPUSD`, `AUDUSD`** · `5×5` · espaço `2× brick` · TP unificado no PM | Ativo em **`WING27`, `WDOF27`** · `5×5` · espaço `2× brick` · TP unificado no PM |
| **Caminhos gravados** | `dados/caminhos/` (`514` JSONs) | `dados/caminhos_b3/` (`56` JSONs limpos) |
| **Histórico PnL Diário** | `dados/historico_pnl_diario.json` | `dados/historico_pnl_diario_b3.json` |

---

## 3. Registro Detalhado das Evoluções Implementadas em 17/12/2026

### A. Infraestrutura, Ponte MT5 & Book DOM Real (`PonteMacB3.mq5`, `backend_api/main.py`, `core_engine/executor.py`)
1. **Resolução automática de terminal MT5 (`_resolver_terminal_mt5()`):** deriva `terminal64.exe` a partir do `origin.txt` de `DIR_MT5_ARQUIVOS`, impedindo que o perfil Forex lesse o terminal da XP quando `MT5_TERMINAL_PATH` não estava definido.
2. **Correção de fuso horário negativo (`UTC-3` XP):** `_normalizar_barra_utc()` (`backend_api/main.py`) e `normalizarTempoUtc()` (`frontend_web/index.html`) corrigidos para não jogar `bar1m` 3h no passado (fim do congelamento na ponta direita do gráfico B3).
3. **Book DOM real na XP (`PonteMacB3.mq5`):** corrigido `AtualizarBook()` (antes enviava melhor preço em `book_bid`/`book_ask`) para acumular o **volume real dos 5 melhores níveis** de compra (`BOOK_TYPE_BUY`) e venda (`BOOK_TYPE_SELL`). Validado ao vivo: `book_disp=True`, `book_util=True`, `imbalance` real (`-0,31` WIN / `-0,24` WDO).
4. **EA unificado nas duas corretoras (`mql5_bridge/PonteMacB3.mq5`):**
   - Whitelist DEMO explícita (`25408677` Tickmill e `50534540` XP) com `InpBloquearReal = true`.
   - Normalização obrigatória por `SYMBOL_TRADE_TICK_SIZE` (`5.0` WIN / `0.5` WDO).
   - Novos comandos: `GIRO_MERCADO_COMPRA|lote|gain_pts`, `GIRO_MERCADO_VENDA|lote|gain_pts`, `GIRO_FECHAR_LADO|COMPRA/VENDA` com magic exclusivo `g_magic_giro = g_magic + 500000` e comentário `"GiroHedge"`.
   - Compilado com `0 errors, 0 warnings` e recarregado tanto no MT5 XP quanto no MT5 Tickmill.

### B. Motor de Telemetria & Proteção Física no MT5 (`core_engine/executor.py`)
1. **Envio real na B3 (XP DEMO `50534540`)** habilitado tanto para Telemetria quanto para Giro Hedge, com append atômico em `ponte_cmd_<ativo>.txt` para nunca sobrescrever comandos simultâneos.
2. **Break Even e Trailing Stop físicos via `TRADE_ACTION_SLTP` (`_mover_stop_mt5_sync`):**
   - **B3:** `WING27` (BE `100→50 pts`, TS `120→40 pts`), `WDOF27` (BE `4→2 pts`, TS `5→2 pts`).
   - **Forex & Ouro:** `FX` (BE `10→3 bps`, TS `12→5 bps`), `XAUUSD` (BE `15→5 bps`, TS `20→8 bps`), arredondamento pelos dígitos oficiais do símbolo e passo mínimo anti-spam de `1,0 bps`.
   - 100% blindado em conta DEMO e nunca altera posições `GiroHedge` (`magic >= 20500000`).
3. **Cooldown de lado oposto `60s`** (`EXECUTOR_COOLDOWN_LADO_OPOSTO_S=60`) nos dois perfis, mantendo `900s` de bloqueio no mesmo lado perdedor após stop.
4. **Equalização de mão por risco na Tickmill (medido direto dos contratos reais):**
   - **Telemetria (`~$15/stop` em todos os 7 pares):** `XAUUSD 0.02`, `GBPUSD 0.08`, `AUDUSD 0.15`, `AUDCAD 0.15`, `USDCAD 0.10`, `USDCHF 0.10`, `USDJPY 0.10`.
   - **Giro Hedge (`~$5/TP` nos 3 ativos ativos):** `XAUUSD 0.01` (bloco padrão `$5,00`), `GBPUSD 0.04` (`0.00125`), `AUDUSD 0.08` (`0.00063`), com buffer de comissão no 0×0 (`tol_zero` negativo).
5. **Persistência Diária Real de PnL + Virada Automática (`00:00 BRT`):**
   - `_ler_mt5()` agora calcula o bloco `dia` direto de `mt5.history_deals_get(00:00 BRT → agora)` (total + por ativo + comissões).
   - Grava automaticamente a cada `30s` em `dados/historico_pnl_diario.json` (Forex) e `dados/historico_pnl_diario_b3.json` (B3).
   - Na virada da meia-noite (`America/Sao_Paulo`), `_verificar_virada_dia()` e `giro.resetar_dia()` zeram os contadores diários do Redis preservando intactas todas as posições abertas.

### C. Giro Hedge Renko Evoluído (`core_engine/giro_renko.py`, `core_engine/executor.py`)
1. **Giro contínuo + Rolagem `0×0` + Preço Médio (`pm_compra`/`pm_venda`):** sem linha amarela pendente adiantada; reabre imediatamente na continuação dos tijolos.
2. **TP Unificado no Preço Médio (`PM ± 1 brick`):** sempre que um lado acumula `≥ 2` pernas abertas (`2/5` a `5/5`), o `executor.py` atualiza fisicamente o TP de **todas** as pernas daquele lado no MT5 (`_atualizar_tp_giro_mt5_sync` + `alvos_pm_desalinhados()`) para fecharem todas juntas no lucro sem deixar ponta presa.
3. **Filtro de Exaustão por Telemetria com Topo/Fundo Estrutural 20m:** semeado das velas M1 do Redis (`semear_faixa()`), só bloqueia compras em `zona_topo` (`≥ 75%` da faixa) e vendas em `zona_fundo` (`≤ 25%` da faixa), com trava de segurança que **nunca bloqueia a 1ª perna de proteção** quando o lado oposto está negativo.
4. **Reconciliação automática Giro interno × MT5 (`reconciliar_mt5()`):** roda a cada `10s` no `monitorar_mt5()` com guarda anti-race de `5s`, eliminando drift entre o estado interno e as ordens reais `GiroHedge`.
5. **Munição `5×5` + Espaçamento `2× brick` (`EXECUTOR_GIRO_HEDGE_MAX_LADO=5`, `EXECUTOR_GIRO_HEDGE_ESPACO_BRICKS=2.0`):** ativado nos dois perfis após validação em simulação nos ticks reais.
6. **Suporte completo a Forex/Ouro no modo `hedge_b3`:** filtro `EXECUTOR_GIRO_ATIVOS=XAUUSD,GBPUSD,AUDUSD`, `moeda="USD"`, precisão decimal de `5` casas para pontos/PM.

### D. Interface Web Profissional (`frontend_web/index.html`, `frontend_web/estudos_chart.js`)
1. **Barra vertical de estudos e régua ponto-a-ponto** (`estudos_chart.js`: cursor, régua com pontos/%/bps/R$/US$, LTA/LTB, raio, linha H/V, canal, retângulo, Fibonacci, ímã OHLC, cores, desfazer).
2. **Controle de tamanho do bloco Renko** por ativo (topo do gráfico, cards e configurações, sincronizado em `b3:config:renko`), marca d'água do ativo, sem logo TradingView e sem grade.
3. **Espelhamento das ordens MT5 + Telemetria + Giro PM** com **linhas finas (`1px`)** e **etiquetas discretas translúcidas na lateral esquerda**:
   - Compra: **verde limão (`#a3e635`)** | Venda: **vermelho (`#ef4444`)** | Stop/BE: **amarelo (`#facc15`)** | Parciais/TPs (incluindo TP/TP PM do Giro): **branco (`#f8fafc`)**.
4. **Placar fixo do dia** exibindo Realizado, Flutuante e Líquido do Dia direto do histórico real do MT5.
5. **Modo compacto + `⛶ Tela Cheia`** dentro da área útil da janela (sem corte por overscan em TV de 27", com seletor rápido de ativo, `L|C|R`, preço e PnL do dia em 1 linha) + botão **`◧`** para recolher a sidebar (`+256 px`).

---

## 4. Simulações Quant Realizadas nos Ticks Reais de 17/12/2026

### Simulação 1 — Entrada no Recuo (`25%–50%`) vs Entrada Imediata (`0%`) em `1.232.403` ticks reais
- **Conclusão:** entrada imediata (`0%`) **venceu em lucro líquido e menor drawdown** em praticamente todos os ativos (`WING27`: `+R$ 1.405,50` DD `-R$ 245` vs `-R$ 448` no recuo `50%`; `WDOF27`: `+R$ 513` DD `-R$ 176` vs `-R$ 334` no recuo `50%`; `GBPUSD`: `+$16,76` DD `-$8,64` vs `-$1,20`). Motivo: **seleção adversa** (perde TPs fáceis de tendência e executa principalmente nas reversões contra). **Mantido `0%` (mercado).**

### Simulação 2 — Grade de Munição (`3×3` a `12×12`) × Espaçamento (`1×` vs `2×` brick) em `791.491` ticks reais da XP (limite `R$ 1.000`)
- Com `1× brick`: aumentar contratos piora o risco (`WDO 4×4` já estoura `-R$ 1.555` de flutuante).
- Com **`2× brick` + `5×5`**:
  - `WING27 (50 pts)`: `0,0%` sem bala · Líquido **`+R$ 1.525,00`** · Pior Flut `-R$ 170,00` · DD `-R$ 101,50`.
  - `WDOF27 (2 pts)`: `0,0%` sem bala · Líquido **`+R$ 570,00`** · Pior Flut `-R$ 130,00` · DD `-R$ 88,50`.
  - **Combinado `WIN + WDO`:** **`+R$ 2.095,00`** líquidos após emolumentos, pior flutuante combinado **`-R$ 178,00`**, DD combinado **`-R$ 106,50`** (quase `10×` abaixo do teto de `R$ 1.000`). **Implementado ao vivo.**

---

## 5. Fechamento do Dia (`17/12/2026 · 16:48 BRT`) & Rodada Kaggle

### B3 — XP DEMO `50534540` (`11:55 – 16:48 BRT`)
- **Realizado hoje:** **`+R$ 1.031,00`** (DD máx realizado: `-R$ 280,00` · todas as 4 frentes positivas!):
  - `WDOF27 [GIRO]`: `65` fechados (`75,4%` WR · PF `1,62`) → **`+R$ 395,00`**
  - `WDOF27 [TELEMETRIA]`: `12` fechados (`66,7%` WR · PF `2,08`) → **`+R$ 260,00`**
  - `WING27 [GIRO]`: `402` fechados (`76,4%` WR · PF `1,24`) → **`+R$ 304,00`**
  - `WING27 [TELEMETRIA]`: `21` fechados (`76,2%` WR · PF `1,34`) → **`+R$ 72,00`**
- **Ponto de atenção no fechamento (`16:48`):** flutuante de `-R$ 1.009,00` concentrado em `5` compras de `WDOF27` abertas antes da virada para `2× brick` durante a queda forte (`5713,5 → 5684,5`, `-29 pts`), zerando automaticamente às `17:15 BRT`.
- **Qualidade de dados:** `56` JSONs limpos em `dados/caminhos_b3/`, `506` velas M1/ativo, `book_util=True`, `Sincronia Giro interno vs MT5 XP: OK`.

### Forex & Ouro — Tickmill DEMO `25408677` (Pós-`06:53 BRT`)
- **Pós-calibração (`06:53 – 16:48 BRT`):** `69` fechados (`46W/23L · 66,7%` WR), Bruto `+$78,51`, Comm `-$26,73`, **Líquido `+$51,78`**, DD máx **`-$33,67`** (vs `-$301,82` antes das `06:53`):
  - Positivos: `GBPUSD +$79,66` (`81,8%` WR · PF `3,59`), `AUDUSD +$24,78` (`84,6%` WR · PF `6,16`), `AUDCAD +$19,45` (`71,4%` WR · PF `2,97`), `XAUUSD +$6,03` (`70,8%` WR).
  - Negativos: `USDJPY -$27,19` (`0W/4L`), `USDCHF -$26,00` (`2W/3L`), `USDCAD -$11,45` (`2W/3L`).

### Kaggle — Rodada Executada às `16:47 BRT` (`projetoquant/b3-ai-trader-kaggle`)
- **Dataset privado atualizado:** `514` caminhos FX + `56` caminhos B3 + `2.146` deals FX + `2.260` deals B3 + snapshots Redis DB 0 e DB 1 (`2,43 MB`).
- **Notebook executado (`COMPLETE`):** saídas baixadas em `logs/kaggle_output/` (`resumo_kaggle.txt`, `melhores_parametros.json`, `grade_stop_alvo.csv`, `curva_capital.png`).
- **Resultado da grade atual (`444` caminhos válidos):** `REVERSAO 10/20 bps` segue líder (`+168,30 bps`), seguida por `8/16 bps` (`+157,80 bps`) e `12/24 bps` (`+157,47 bps`), contra `NORMAL` negativo em 100% das grades (`-170` a `-219 bps`).

---

## 6. Checklist Prioritário para a Nova Conversa
1. **Evoluir o notebook do Kaggle (`kaggle/otimizar_forex_ouro.ipynb`):**
   - Incluir análise dedicada de **`caminhos_b3/` + `mt5_deals_b3.json`** (`WING27` e `WDOF27` separados do Forex).
   - Filtrar deals/caminhos **pós-`17/12 06:53 BRT`** para não misturar o histórico antigo pré-calibração (`USDBRL`/`HK50`).
   - Testar simulação de **stop de ciclo de emergência por ativo** no `WDOF27` (ex.: zerar ciclo se flutuante do ativo passar de `-R$ 400` ou usar bloco `2,5–3,0 pts` no WDO).
2. **Revisar os 3 pares negativos no Forex (`USDJPY`, `USDCHF`, `USDCAD`):** avaliar pausar ou calibrar stops/alvos específicos na Tickmill com base no Kaggle v2.
3. **Validar a 1ª virada automática de dia (`00:00 BRT`):** conferir `dados/historico_pnl_diario.json` e `dados/historico_pnl_diario_b3.json` com o fechamento de `2026-12-17` preservado e o dia `2026-12-18` começando limpo em `0,00`.
4. **Acompanhar o 1º pregão inteiro da B3 (`09:05–17:15`) com o pacote completo** (`5×5` + `2× brick` + `TP PM` + Book DOM real + BE/TS físico) desde a abertura.
