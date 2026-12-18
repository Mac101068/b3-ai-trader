# Handoff — Nova Conversa: Otimização de Estratégias (AI Trader)

> **Data do ponto de partida:** 18/12/2026 · 08:15 BRT  
> **Pasta do projeto:** `C:\Users\Lucas\.config\freebuff-desktop\local-projects\136541f9-fcc1-4b51-854b-a41c700ff39f`  
> **Python do projeto:** `C:\Users\Lucas\AppData\Local\Programs\Python\Python312\python.exe` (NÃO usar venv de outros projetos)  
> **Objetivo da próxima conversa:** analisar os dados reais acumulados de **B3 (`WING27` / `WDOF27`)**, **Forex/Ouro (7 pares)** e **Scalper agressivo no `USTEC`**, evoluir o pipeline quantitativo (**Kaggle v3** com features da Telemetria Fase 1) e **otimizar individualmente cada ativo e estratégia** (Giro Hedge Renko + Telemetria) separando estatísticas por origem (`TELEMETRIA`, `GIRO`, `MANUAL`).

---

## 1. Segurança e Regras Obrigatórias
- **Contas alvo 100% DEMO — nunca operar conta real:**
  - **Forex, Ouro & Índices EUA (Tickmill):** conta DEMO `25408677` (`USD`, `HEDGING`).
  - **B3 (XP Investimentos):** conta DEMO `50534540` (`XPMT5-DEMO`, `BRL`, `HEDGING`).
- **Segredos:** `.env` e `.env.b3` estão no `.gitignore` (assim como `.export_tmp/`, `logs/`, `dados/caminhos*/` e `dados/historico_pnl_diario*.json`). **Nunca** imprimir nem commitar tokens (`KAGGLE_API_TOKEN`) ou credenciais.
- **Git:** `origin` = `https://github.com/Mac101068/b3-ai-trader.git` (branch `main`). **Nunca** executar `git push` sem pedido explícito do usuário.
- **Idioma:** responder sempre em **português do Brasil**.

---

## 2. Arquitetura Vigente (2 Perfis Isolados · Mesmo Código · Mesmo Redis Local)

| Recurso | Perfil 1 — Forex, Ouro & USTEC (`USD`) | Perfil 2 — B3 (`BRL`) |
|---|---|---|
| **Painel Web** | `http://localhost:8000/forex` | `http://localhost:8001/b3` |
| **Ambiente** | `.env` | `.env.b3` |
| **Moeda Oficial** | `USD` (`US$`) | `BRL` (`R$`) |
| **Redis DB / Canais** | `db=0` · `b3:canal:*` | `db=1` · `b3xp:canal:*` |
| **Terminal MT5** | `C:\Program Files\Tickmill MT5 Terminal\terminal64.exe` | `C:\Program Files\MetaTrader 5 Terminal\terminal64.exe` |
| **Conta MT5** | Tickmill DEMO `25408677` | XP DEMO `50534540` |
| **Telemetria (Fase 1)** | `PONTE_SCORE_MINIMO=60` · 7 pares ativos (`USTEC` desligado na Telemetria) | `WING27` (Normal) + `WDOF27` (`REVERSAO`) + Correlação Inversa `WIN×WDO` |
| **Giro Hedge Renko** | Ativo em **8 ativos** (`XAUUSD`, `GBPUSD`, `AUDUSD`, `AUDCAD`, `USDCAD`, `USDCHF`, `USDJPY`, `USTEC`) | Ativo em **`WING27`** (`15R / 75 pts`, `5×5`, espaço `2×`) · `WDOF27` desligado no Giro |
| **Caminhos gravados** | `dados/caminhos/` | `dados/caminhos_b3/` |
| **Histórico PnL Diário** | `dados/historico_pnl_diario.json` | `dados/historico_pnl_diario_b3.json` |

---

## 3. Calibração Operacional Ativa por Ativo (Ponto de Partida para Otimização)

### Perfil 1 — Tickmill DEMO `25408677` (`USD`)
- **Proteção Global:** Stop de Emergência Giro `-$120/ativo`, Cooldown lado oposto `60s`, Cooldown pós-stop `2.0×`, `PONTE_SCORE_MINIMO=60`.
- **BE / TS Telemetria:**
  - **FX:** BE `+10 → +3 bps` · TS `+12` dist `5 bps` (passo mín `1.0 bps`).
  - **XAUUSD:** BE `+15 → +5 bps` · TS `+20` dist `8 bps`.

| Ativo | Telemetria | Direção Telemetria | Stop Telemetria | Giro Hedge | Brick Giro | Espaço | Máx/Lado | Lote Giro | Filtro Exaustão |
|---|---|---|---|---|---|---|---|---|---|
| `XAUUSD` | Ativa | `REVERSAO` | `15 bps` | Ativo | `3.5` | `2.0×` | `5×5` | `0.02` | Ligado |
| `GBPUSD` | Ativa | `NORMAL` | padrão | Ativo | `0.0008` | `2.0×` | `5×5` | `0.06` | Ligado |
| `AUDUSD` | Ativa | `NORMAL` | padrão | Ativo | `0.0004` | `2.0×` | `5×5` | `0.12` | Ligado |
| `AUDCAD` | Ativa | `NORMAL` | padrão | Ativo | `0.0005` | `2.0×` | `5×5` | `0.14` | Ligado |
| `USDCAD` | Ativa | `REVERSAO` | `6 bps` | Ativo | `0.0007` | `2.0×` | `5×5` | `0.10` | Ligado |
| `USDCHF` | Ativa | `REVERSAO` | `10 bps` | Ativo | `0.0005` | `2.0×` | `5×5` | `0.09` | Ligado |
| `USDJPY` | Ativa | `REVERSAO` | `6 bps` | Ativo | `0.090` | `2.0×` | `5×5` | `0.09` | Ligado |
| **`USTEC`** | **Desligada** | — | — | **Scalper Ativo** | **`5.0 pts`** (`TP=5 pts`) | **`1.0×`** (todo bloco) | **`8×8`** | **`0.10`** (`~$0,50/TP`) | **Desligado (`0`)** |

### Perfil 2 — XP Investimentos DEMO `50534540` (`BRL`)
- **Proteção Global:** Stop de Emergência Giro `WING27 -R$ 500` / `WDOF27 -R$ 400` (cooldown `120s`), Cooldown Telemetria `180s` (`2.0×` pós-stop), Cooldown lado oposto `60s`, Correlação Inversa `WIN × WDO` ativa.

| Ativo | Telemetria | Direção Telemetria | BE / TS Físico MT5 | Giro Hedge | Brick Giro | Espaço | Máx/Lado | Lote Giro |
|---|---|---|---|---|---|---|---|---|
| `WING27` | Ativa | `NORMAL` | BE `+140→+60` · TS `+160` dist `50 pts` | Ativo | `75 pts` (`15R`) | `2.0×` | `5×5` | `1.0` |
| `WDOF27` | Ativa | `REVERSAO` | BE `+4→+2` · TS `+5` dist `2 pts` | Desligado (`EXECUTOR_GIRO_ATIVOS=WING27`) | (`10 pts` config base) | `2.0×` | `5×5` | `1.0` |

---

## 4. Evoluções Consolidadas nesta Release (17–18/12/2026)

### A. Separação de Moedas, Kaggle v2 & Estudo Renko (`8R`–`20R`)
- Moeda 100% separada por perfil (`USD` no Forex/Ouro/USTEC, `BRL` na B3) no backend, executor, histórico diário e interface.
- Notebook `kaggle/otimizar_forex_kaggle.ipynb` evoluído para **v2** (análise separada Forex pós-calibração vs B3 + simulação de stop de emergência de ciclo).
- Estudo de frequência de tijolos Renko (`8R`, `9R`, `10R`, `13R`, `15R`, `20R`) serviu de base para calibrar `WING27` em `15R` (`75 pts`) e derivar os bricks proporcionais dos pares de Forex pela volatilidade/ATR real medida na Tickmill.

### B. Telemetria Fase 1 + Correlação Inversa `WIN × WDO`
- **`core_engine/ponte_macos.py` & `core_engine/executor.py`:**
  - Score de confiabilidade (`0–100`) combinando volume real/relativo, desvio da VWAP (`vwap_z`), regime de ATR (`atr_ratio`), posição na faixa estrutural 60m (`pos_faixa_60m`), tendência M5 (`tendencia_m5`) e, na B3, **Correlação Inversa `WIN × WDO`** (`correlacao_inversa_b3()`, consciente de `EXECUTOR_INVERTER_ATIVOS=WDOF27`: `CONFLUENTE +12`, `DIVERGENTE -15`, `DIVERGENCIA_FORTE` bloqueia).
  - Todos os indicadores (`score_confiabilidade`, `corr_b3_*`, `vwap_z`, `atr_ratio`, etc.) são persistidos nos JSONs de caminhos (`dados/caminhos/` e `dados/caminhos_b3/`) prontos para modelagem no Kaggle v3.
- **Correções da Auditoria de Madrugada (18/12):**
  - Corrigido cálculo de fuso horário de mercado fechado na B3 (`_ler_mt5()` agora fixa `UTC-3` na XP e só confia no tick Forex quando fresco `≤ 5 min`), eliminando o vazamento de deals do dia anterior na virada de meia-noite.
  - Corrigido `ZerarGiro()` em `mql5_bridge/PonteMacB3.mq5` para usar `g_magic_giro` (e restaurar `g_magic` ao final); EA recompilado com `0 errors, 0 warnings` nos dois terminais MT5.

### C. Giro Hedge Renko Multi-Ativo + Scalper `USTEC`
- **`core_engine/giro_renko.py`:** suporte completo a overrides individuais por ativo (`EXECUTOR_GIRO_HEDGE_BRICK_<ATIVO>`, `ESPACO_BRICKS_<ATIVO>`, `MAX_LADO_<ATIVO>`, `FILTRO_EXAUSTAO_<ATIVO>`), `val_ponto` real em USD para crosses (`AUDCAD`, `USDCAD`, `USDCHF`, `USDJPY`) e branch dedicado para índices/CFDs (`USTEC`, `US500`, `HK50`, `BTCUSD` com `val_ponto=1.0`, `tol_zero=0.0`).
- Todos os 7 pares de Forex/Ouro ativados nas duas frentes para coleta e refinamento individual, mais **`USTEC`** configurado como **scalper agressivo** (`brick=5.0`, `1× brick`, `lote=0.10`, `8×8`, sem filtro de exaustão, Telemetria desligada).

### D. Desvinculação Gráfico × Robô + Aba "Configuração dos Ativos"
- **`frontend_web/index.html` & `backend_api/main.py`:**
  - Bloco Renko visual do topo do gráfico (`localStorage` `b3_renko_visual_v2`) 100% desvinculado do robô (nunca envia POST para o backend; botão `⟲ Robô` apenas copia para visualização).
  - Novos endpoints `GET /api/configuracao/ativos` e `POST /api/configuracao/ativo` alimentando a nova página **Configuração dos Ativos**, exibindo calibração operacional real lado a lado com estatísticas MT5 Hoje, Histórico Multi-dia e Telemetria Fase 1.

### E. Menu Hambúrguer (`☰`) + 7 Páginas + Contabilidade Única MT5 Real
- **`frontend_web/index.html`:** novo menu `☰` ao lado de `AI Trader` com 7 páginas dedicadas sem barra de rolagem desnecessária:
  1. **Gráfico** (tela principal limpa em altura total `flex-1 min-h-0`)
  2. **Telemetria** (cards de microestrutura, métricas, eventos do sistema e stream WebSocket; removido link quebrado do Yahoo Finance)
  3. **Configuração dos Ativos**
  4. **Painel & Risco**
  5. **Operações** (padrão `MT5 Real (Hoje · incl. Manuais)` + alternador `Decisões Internas` + coluna `Origem`)
  6. **Eficiência**
  7. **Camadas**
- **Contabilidade Única (`core_engine/executor.py`):** todas as posições abertas e negócios fechados reais do MT5 (`history_deals_get`, com lookup de abertura 24h via `position_id`) recebem etiqueta `origem` = `TELEMETRIA` | `GIRO` | `MANUAL`, garantindo que **Placar do Dia = Soma dos Ativos = Soma das Origens = Relatório do MT5** (ao centavo), inclusive para ordens abertas manualmente no terminal.

### F. Gestão Interativa de Ordens no Gráfico (`SL`/`TP` por Arraste + `X` Vetorial)
- **`frontend_web/estudos_chart.js` (`?v=20261218b`), `backend_api/main.py`, `core_engine/executor.py`:**
  - Arrastar direto da linha de `ENTRADA` (Compra: baixo=`SL`, cima=`TP`; Venda: cima=`SL`, baixo=`TP`) ou das linhas de `SL`/`TP` existentes, com preview financeiro em tempo real para o lote real da posição e `Esc` para cancelar.
  - Botão **`X`** vetorial nítido com confirmação em 2 cliques: na `ENTRADA` (`FECHAR?` zera a posição no MT5) e no `SL`/`TP` (`REMOVER?` limpa o stop/alvo para `0`).
  - Trava `_tickets_sltp_manual` no executor impede que o `TP PM` automático do Giro sobrescreva um alvo ajustado manualmente pelo usuário no gráfico.
  - Novos endpoints `POST /api/mt5/posicao/sltp` e `POST /api/mt5/posicao/fechar` com resposta síncrona via Redis e guarda 100% DEMO + validação de `tick_size`/`stops_level`.

---

## 5. Pontos de Atenção Imediatos no Início da Próxima Conversa
1. **Gráfico duplicado de `USTEC` no MT5 Tickmill:** durante o teste ao vivo de `08:09 BRT`, 1 comando do executor abriu 2 ordens idênticas (`#403895859` e `#403895860`) porque havia **2 gráficos de `USTEC` com `PonteMacB3` anexado** lendo o mesmo `ponte_cmd_USTEC.txt`.
   - **Ação recomendada (código):** adicionar trava de instância única por símbolo via `GlobalVariable` (ex.: `PMB3_LOCK_<SYMBOL>`) no `OnInit()` / `OnDeinit()` do `mql5_bridge/PonteMacB3.mq5` para impedir definitivamente duplicação caso dois gráficos do mesmo ativo fiquem abertos.
2. **Acompanhamento do 1º pregão inteiro da B3 (18/12 · 09:05–17:15 BRT)** rodando desde a abertura com `WING27` (`15R / 75 pts`), `WDOF27` (`REVERSAO`), Correlação Inversa `WIN×WDO` e contabilidade unificada.

---

## 6. Checklist Prioritário — Otimização de Estratégias
1. **Blindagem contra execução duplicada no EA (`mql5_bridge/PonteMacB3.mq5`):**
   - Implementar lock de instância única por símbolo no `PonteMacB3.mq5` e recompilar nos terminais Tickmill e XP.
2. **Auditoria de Desempenho por Ativo × Origem (`TELEMETRIA` vs `GIRO` vs `MANUAL`):**
   - Extrair relatório completo do dia (`18/12`) nos dois perfis (`dados/historico_pnl_diario*.json` + `mt5.history_deals_get`) separando Win Rate, Profit Factor, Payoff, Comissões e Drawdown por ativo e por estratégia.
   - Avaliar especificamente o comportamento do **Scalper `USTEC`** (`5 pts`, `1×`, `8×8`, `0.10`) em sessões de alta volatilidade (abertura NY `11:30 BRT`): taxa de fechamento, acúmulo máximo de pernas, necessidade de stop de ciclo ou filtro de tendência/volatilidade extrema.
3. **Kaggle v3 — Otimização Individual por Ativo + Feature Importance da Telemetria Fase 1:**
   - Exportar dataset atualizado (`exportar_para_kaggle.py`) com os novos caminhos contendo `score_confiabilidade`, `vol_ratio`, `vwap_z`, `atr_ratio`, `pos_faixa_60m`, `tendencia_m5` e `corr_b3_status`.
   - Otimizar por ativo:
     - **Telemetria:** `NORMAL` vs `REVERSAO`, `stop_bps` / `alvo_bps`, `score_minimo` ideal por ativo, peso dos fatores da Fase 1 e filtro de horário/sessão (Ásia vs Londres vs NY).
     - **Giro Hedge Renko:** `brick` ótimo, `espaco_bricks` (`1.0×` vs `1.5×` vs `2.0×`), `max_lado`, `stop_emergencia` e ativação/desativação do `filtro_exaustao` por ativo (incluindo `USTEC` e eventual reativação ou descarte do Giro no `WDOF27`).
4. **Aplicação Cirúrgica da Calibração Individual:**
   - Atualizar parâmetros vencedores via `.env`, `.env.b3` e página **Configuração dos Ativos**, mantendo controle de risco homogêneo e validando no próximo ciclo.

---

## 7. Referências Rápidas de Operação
- **Painéis ativos:** `http://localhost:8000/forex` (Tickmill DEMO `25408677`, USD) · `http://localhost:8001/b3` (XP DEMO `50534540`, BRL).
- **Arquivos-chave:**
  - `core_engine/executor.py` — Motor de execução DEMO, BE/TS físico, SL/TP interativo, contabilidade única MT5, virada diária.
  - `core_engine/giro_renko.py` — Motor Giro Hedge Renko (`hedge_b3`), TP PM unificado, overrides individuais por ativo.
  - `core_engine/ponte_macos.py` — Telemetria Fase 1 (`score_confiabilidade`), microestrutura e Correlação Inversa `WIN × WDO`.
  - `mql5_bridge/PonteMacB3.mq5` — EA unificado MT5 (Tickmill + XP) com Book DOM 5 níveis e whitelist DEMO.
  - `backend_api/main.py` — API FastAPI, WebSocket, `/api/configuracao/ativos`, `/api/mt5/posicao/sltp` e `/fechar`.
  - `frontend_web/index.html` & `frontend_web/estudos_chart.js` — Interface 7 páginas (`☰`), gráfico desvinculado, estudos e gestão interativa de ordens (`SL`/`TP`/`X`).
  - `exportar_para_kaggle.py` & `kaggle/otimizar_forex_kaggle.ipynb` — Pipeline de exportação e otimização no Kaggle.
