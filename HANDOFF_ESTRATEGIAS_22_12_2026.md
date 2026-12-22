# Handoff para nova conversa — Estratégias (B3 AI Trader)

> **Data:** 22/12/2026 (fechamento desta consolidação por volta de 09:45 BRT)  
> **Repositório:** `https://github.com/Mac101068/b3-ai-trader` (branch `main`)  
> **Pasta local:** `C:\Users\Lucas\.config\freebuff-desktop\local-projects\136541f9-fcc1-4b51-854b-a41c700ff39f`  
> **Python do projeto:** `C:\Users\Lucas\AppData\Local\Programs\Python\Python312\python.exe`  
> **Objetivo da próxima conversa:** analisar o desempenho e evoluir as estratégias (`MACD_ZERO`, Telemetria/Absorção, Giro Hedge Renko) com base no estado real de 22/12/2026, nos dados já coletados e nas pendências abaixo.

Este documento complementa `CONSOLIDACAO_PROJETO.md` (20/12/2026) e registra o que mudou até 22/12/2026, o estado operacional dos dois perfis, os parâmetros de estratégia vigentes e uma lista priorizada de hipóteses para a próxima conversa.

---

## 1. Regras obrigatórias (não negociar)

1. **Contas DEMO somente — nunca operar conta real.**
   - Forex/Ouro/Cripto/Índices (Tickmill): conta DEMO `25408677`, moeda `USD`, `HEDGING`, terminal `C:\Program Files\Tickmill MT5 Terminal\terminal64.exe`.
   - B3 (XP Investimentos): conta DEMO `50534540` (`XPMT5-DEMO`), moeda `BRL`, `HEDGING`, terminal `C:\Program Files\MetaTrader 5 Terminal\terminal64.exe`.
   - EA tem whitelist DEMO; executor bloqueia envio se conta real.
2. **Segredos:** `.env`, `.env.b3`, `logs/`, `dados/`, `tools/` são ignorados pelo Git. Nunca imprimir nem commitar tokens, senhas ou chaves. `_ler_env_perfil` filtra chaves com `TOKEN/KEY/SECRET/PASS`.
3. **Git:** `origin` = `https://github.com/Mac101068/b3-ai-trader.git`, branch `main`. Só fazer `git push` com pedido explícito do usuário.
4. **Idioma e postura:** responder em português do Brasil, curto e direto; validar mudanças com o menor teste útil (`py_compile`, `node --check`, teste focado, checagem de endpoint/Redis).
5. **Não alterar arquivos, Redis ou ordens sem pedido** quando o pedido for apenas análise.

---

## 2. Arquitetura vigente (mesmo código, dois perfis)

| Recurso | Perfil Forex/Ouro/Cripto/Índices (Tickmill) | Perfil B3 (XP) |
|---|---|---|
| Painel web | `http://localhost:8000/forex` (ou `/`) | `http://localhost:8001/b3` |
| Ambiente | `.env` | `.env.b3` |
| Moeda | `USD` (`US$`) | `BRL` (`R$`) |
| Redis | DB `0`, canais `b3:canal:*` | DB `1`, canais `b3xp:canal:*` |
| Conta DEMO | `25408677` | `50534540` |
| Ativos habilitados na config | `USTEC, US500, USDJPY, BTCUSD, USDCHF, AUDUSD, AUDCAD, XAUUSD, HK50, USDBRL, USDCAD` | `WING27, WDOF27` |
| `EXECUTOR_ENVIAR_MT5` | `1` | `1` |
| Logs | `logs/*.err.log` (conforme perfil) | `logs/backend_b3.*`, `logs/ponte_b3.*`, `logs/executor_b3.*`, `logs/agente_ia_b3.*` |

Fluxo:

```
MT5 (EA PonteMacB3.mq5)  <─ arquivos MQL5\Files / socket ─>  core_engine/ponte_macos.py
        │                                                        │ telemetria + M1 + MACD + MACD sombra tick
        │                                                        ▼
        │                                                  Redis local 127.0.0.1:6379 (DB0/DB1)
        │                                                        │
        └── ordens / SL / TP <─ executor.py / giro_renko.py <────┘
                                     │
                                     ▼
                         backend_api/main.py (FastAPI :8000 / :8001)
                                     │ REST + WebSocket
                                     ▼
                         frontend_web/ (index.html + app.js + estudos_chart.js)
```

Componentes-chave: `core_engine/executor.py` (estratégias, risco, envio MT5, reconciliação, contabilidade por origem), `core_engine/ponte_macos.py` (microestrutura, M1, MACD M1 e MACD sombra por tick), `core_engine/giro_renko.py` (Giro Hedge Renko), `core_engine/indicadores/macd.py` (novo módulo MACD reutilizável), `backend_api/main.py`, `frontend_web/`, `mql5_bridge/PonteMacB3.mq5`.

---

## 3. Estado operacional real em 22/12/2026 (~09:45 BRT)

### 3.1 B3 (XP DEMO `50534540`, Redis DB1)

- Processos ativos: backend `:8001` (reiniciado às 09:14, PID 24096, após adicionar `ativos_padrao`), ponte, executor, agente IA; MT5 XP aberto.
- `b3:config:risco` **existia ausente durante toda a manhã** (o robô ignorava tudo com `robo_ativo=false` / `sem_permissao`; só o Giro Hedge em WING27 operava, pois `EXECUTOR_GIRO_ATIVOS=WING27`).
  - Às 09:22:26 foi salva pela API (`POST /api/configuracao`) a configuração: `capital_total=50000`, `risco_por_operacao_pct=1`, `stop_loss_pct=0.15`, `take_profit_pct=0.30`, `max_posicoes_abertas=3`, `stop_financeiro_usd=0`, `conta_demo=50534540`, `operar=true`, `ativos=["WING27","WDOF27"]`, `ativo="WING27"`, `parametros_ativos={}`.
  - Logo depois a telemetria passou a mostrar `robo_ativo=true`, `pode_operar=true`, `ativos_autorizados=["WDOF27","WING27"]`.
  - **Atenção:** essa configuração vive só no Redis DB1; não existe em arquivo. Salvar novamente pelo painel B3 (`http://localhost:8001/b3` → Configuração dos Ativos) ou manter backup.
- Snapshot do dia (09:45 BRT, `b3:mt5:posicoes`):
  - Conta: saldo `R$ 1.038.585,60`, equity `R$ 1.038.440,60`, flutuante `-R$ 145,00`.
  - Dia: realizado `+R$ 133,00`, flutuante `-R$ 145,00`, líquido `-R$ 12,00`, 14 fechados, 9W / 3L.
  - Por origem: `GIRO` `+R$ 105,00` (11 fechados, 8W/2L); `MACD` `+R$ 28,00` (3 fechados, 1W/1L); `TELEMETRIA` e `MANUAL` zerados.
  - Por ativo: `WING27` `+R$ 103,00` (13 fechados, 8W/3L); `WDOF27` `+R$ 30,00` (1 fechado, 1W/0L).
  - Posições abertas: 3 pernas `GIRO` COMPRA em `WING27`, lote 1.0, entradas `168495 / 168180 / 168050`, TP unificado `168315`, PM `168241,67`; nada aberto em `WDOF27` no momento da leitura.
- Giro (DB1, `b3:executor:giro`): modo `hedge_b3`, `ativos_permitidos=["WING27"]`; `WING27` com brick `75` pts, gain `75`, `max_por_lado=3`, exaustão ligada, filtro MACD do Giro **desligado** (`EXECUTOR_GIRO_MACD_FILTRO=0`); `WDOF27` sem hedge (Giro desligado para ele).
- MACD_ZERO em B3: ativo em `WING27,WDOF27`; trades reais DEMO observados abrindo e fechando em segundos por stop (ex.: WDOF27 VENDA 5671,50 stop 5673,00 fechada em ~9 s; 5672,00 stop 5680,50 → +R$ 30,00). Amostra ainda pequena.

### 3.2 Forex/Ouro/Cripto/Índices (Tickmill DEMO `25408677`, Redis DB0)

- `b3:config:risco` existente e com `operar=true`, `stop_financeiro_usd=10`, 11 ativos (inclui `HK50` e `USDBRL`, ocultos no painel), `max_posicoes_abertas=2`.
- Snapshot do dia: 615 fechados, 391W / 223L, realizado `-US$ 366,59`, flutuante `-US$ 295,94`; 26 posições abertas (maioria `GIRO`: AUDUSD, USDCAD, AUDCAD, BTCUSD, GBPUSD, USTEC, XAUUSD, EURUSD, USDCHF).
- Giro ativo em `XAUUSD, GBPUSD, AUDCAD, USDCAD, USTEC, BTCUSD, EURUSD` (mais pares com calibração no `.env`); `EXECUTOR_GIRO_HEDGE_MAX_LADO=3` global com overrides por ativo; filtro de exaustão ligado (exceto USTEC e BTCUSD); filtro MACD do Giro ligado (`EXECUTOR_GIRO_MACD_FILTRO=1`); `EXECUTOR_GIRO_STOP_EMERG_USD=60`.
- MACD_ZERO ativo em `GBPUSD, AUDUSD, AUDCAD, USDCAD, USDCHF, USDJPY, USTEC, EURUSD`; `PONTE_MACD_BLOQUEAR_CONTRARIO=1`.

> Observação: estes números são uma foto do momento; antes de qualquer conclusão estatística, reconcilie com `/api/operacoes`, `b3:mt5:posicoes` e `dados/historico_pnl_diario*.json`.

---

## 4. Estratégias atuais — regras e parâmetros vigentes

### 4.1 MACD clássico 12/26/9 em bps (indicador base)

- Fonte de decisão: `direcao_macd` (histograma) calculado na ponte sobre **fechamentos M1**: `(EMA12 - EMA26) / preço * 10000`, sinal = EMA9, `hist = macd - sinal`.
- Histórico e fórmulas completas: `DOC_INDICADOR_MACD.md`; módulo reutilizável novo: `core_engine/indicadores/macd.py` (`MACDCalculator`, `MACDParams`, `macd_fechamentos`), com testes em `tests/test_indicador_macd.py`.
- A ponte ainda usa a função M1 própria para a decisão; o modo sombra por tick já usa o novo módulo.

### 4.2 Estratégia `MACD_ZERO` (ordem mãe)

- **Entrada** a mercado no fechamento de vela M1: usa `hist_anterior` para o lado e exige confirmação `hist_atual` do mesmo lado; exige `|hist| >= EXECUTOR_MACD_HIST_MIN_BPS` nos dois (hoje `0.8` nos dois perfis); `EXECUTOR_MACD_HIST_MAX_BPS=0` (sem teto).
- **Sem TP**; **stop de segurança** = `EXECUTOR_MACD_STOP_TICKS=2` blocos/ticks além do máximo/mínimo do candle-sinal.
- **Saída:** cruzamento do histograma contra a posição, confirmado por barra M1 fechada (`EXECUTOR_MACD_SAIDA_BARRA_FECHADA=1`); stop financeiro global também vale. BE/trailing desligados para `MACD_ZERO`.
- **Lote:** `EXECUTOR_MACD_ZERO_LOTE` (default `0.5`; não definido no `.env.b3` — logs mostram 0,5 em B3).
- **Bloqueio manual:** fechar pelo `X` grava bloqueio de reentrada no mesmo lado por `EXECUTOR_MACD_BLOQUEIO_MANUAL_S` (default 300 s).
- **Ativos e filtros por perfil hoje:**
  - `.env` (Forex): `EXECUTOR_MACD_ZERO_ATIVOS=GBPUSD,AUDUSD,AUDCAD,USDCAD,USDCHF,USDJPY,USTEC,EURUSD`; `PONTE_MACD_BLOQUEAR_CONTRARIO=1`.
  - `.env.b3`: `EXECUTOR_MACD_ZERO_ATIVOS=WING27,WDOF27`; `PONTE_MACD_BLOQUEAR_CONTRARIO=0` (filtro de absorção desligado na B3); `EXECUTOR_MACD_HIST_MIN_BPS=0.8`; `EXECUTOR_MACD_STOP_ZERO=1`; `EXECUTOR_MACD_STOP_TICKS=2`; `EXECUTOR_MACD_SAIDA_BARRA_FECHADA=1`.
- **Ponto de atenção observado na B3:** o stop de segurança do `MACD_ZERO` fica muito próximo em `WDOF27` (1–2 pontos, ex.: 5671,50 → 5673,00) e as ordens estão morrendo por stop em 2–10 s (diversas entradas seguidas, PnL acumulado levemente negativo no MACD de WDOF27/WING27 apesar de +R$ 28 no consolidado do dia). Hipótese principal para a próxima conversa: calibrar `EXECUTOR_MACD_STOP_TICKS`/distância mínima em pontos (ou stop por ATR) por ativo, separado entre `WING27` e `WDOF27`, com backtest antes de alterar ao vivo.

### 4.3 Telemetria / Absorção (microestrutura)

- Calculada na ponte (`ponte_macos.py`): delta, agressão, imbalance, book, VWAP, ATR, faixa 60m, tendência M5, score de confiabilidade 0–100, correlação inversa `WIN × WDO` na B3 (consciente de `EXECUTOR_INVERTER_ATIVOS`).
- Entrada por absorção/exaustão com `PONTE_SCORE_MINIMO`: Forex `60`; B3 sem override no `.env.b3` (default do código; conferir na ponte antes de mexer).
- Bloqueio por MACD contrário na absorção: ligado no Forex (`PONTE_MACD_BLOQUEAR_CONTRARIO=1`), desligado na B3.
- Stop/alvo por ativo em bps via `EXECUTOR_STOP_BPS_<ATIVO>` / `EXECUTOR_GAIN_BPS_<ATIVO>`; `EXECUTOR_INVERTER_ATIVOS` define modo `REVERSAO` (hoje Forex: `USDJPY,USDCHF,USDCAD,XAUUSD`; B3: `WDOF27,USDJPY,USDCHF,USDCAD`).
- Parâmetros vigentes no Forex (não secretos): GBPUSD stop 10 / gain 6; AUDUSD 5/4; AUDCAD 6/2; USDCAD 10/6; USDCHF 10/4; USDJPY 10/2; XAUUSD 3/6; EURUSD (sem override no grep). B3: WDOF27 stop 7,9 / gain 8,8. Lotes de telemetria no Forex: XAUUSD 0,02; GBPUSD 0,08; AUDUSD 0,15; AUDCAD 0,15; USDCAD/USDCHF/USDJPY 0,06; EURUSD 0,10.
- BE/TS físico no MT5 e segurança USD (`core_engine/seguranca_usd.py`) conforme o perfil; ver `CONSOLIDACAO_PROJETO.md` e `.env`/`.env.b3`.

### 4.4 Giro Hedge Renko (`giro_renko.py`)

- Modo `hedge_b3`: blocos Renko, hedge por lado, preço médio (PM) e TP PM unificado; reconciliação com posições MT5 de magic `g_magic_giro`.
- **B3:** ativo só em `WING27` (`EXECUTOR_GIRO_ATIVOS=WING27`); brick `75 pts` (`EXECUTOR_GIRO_HEDGE_BRICK_WIN=75`), gain `75`, tol `5`, `max_por_lado=3`, espaço `2,0` bricks, stop emergência `R$ 500` (WIN) / `400` (WDO), cooldown pós-stop `120 s`, lote `1.0`; filtro de exaustão ligado; filtro MACD do Giro desligado (`EXECUTOR_GIRO_MACD_FILTRO=0`). `WDOF27` tem calibração base no `.env.b3` (brick 10, gain 10, tol 0,2) mas **não está habilitado no Giro**.
- **Forex:** 7–9 ativos; brick por ativo (`XAU 3.5`, `GBPUSD 0.0008`, `AUDUSD 0.0004`, `AUDCAD 0.0005`, `USDCAD 0.0007`, `USDCHF 0.0005`, `USDJPY 0.090`, `EURUSD 0.0006`, `USTEC 5.0`, `BTCUSD 10.0`), `max_por_lado=3` global com overrides (`USDCHF 1`, `AUDUSD/AUDCAD/EURUSD 2`, demais 3), `USTEC` sem filtro de exaustão, `BTCUSD` com straddle e `zerar_0x0`, `EXECUTOR_GIRO_MACD_FILTRO=1`.
- Pontos para a próxima conversa: decidir se `WDOF27` entra no Giro Hedge (com que brick/espaço/max_lado e filtro de exaustão); avaliar ligar `EXECUTOR_GIRO_MACD_FILTRO=1` na B3; revisar `max_por_lado` e stop de emergência de ciclo com base nos dados de 22/12.

### 4.5 Contabilidade única por origem

- Toda posição/deal MT5 recebe `origem` em `MACD | TELEMETRIA | GIRO | MANUAL` (inclui manuais feitos no terminal). O painel mostra:
  - Cartões por origem no topo do gráfico (`MACD`, `Telemetria`, `Giro Hedge`, `Manual (MT5)`) — `atualizarPnlPorOrigem()` em `frontend_web/app.js` (novo em 22/12).
  - Página **Operações** (`MT5 Real (Hoje)`), **Eficiência** e cartões do ativo; tudo reconciliado com `/api/operacoes` e `b3:mt5:posicoes.dia`.
  - **Cuidado de leitura:** os cartões por origem são **da conta inteira** (não filtram o ativo selecionado). Para PnL do ativo, usar os cartões `Realizado/Flutuante/Líquido (<ATIVO>)`.

---

## 5. O que mudou em 22/12/2026 (ainda sem commit antes deste handoff)

| Arquivo | Mudança |
|---|---|
| `frontend_web/app.js` | (a) perfil B3 não usa mais seed Forex: `ATIVOS_SEED` vazio na B3, `garantirAtivo` rejeita ativo não-B3, configuração/telemetria trazem `WING27/WDOF27`; (b) cartões **PnL por origem** no topo; (c) terceiro painel **MACD sombra TICK (F0)** com canvas, botão `TICK: ON/OFF`, badge `PRONTO/ESQUENTANDO`, comparador `M1 ▲ · TICK ▲ · OK/DIVERGE`, altura arrastável e limite de 600 amostras. |
| `frontend_web/index.html` | Ticker inicial `--` (não mais `USTEC`); container `#pnl-por-origem`; markup do painel MACD tick sombra. |
| `frontend_web/app.css` | Altura ajustável do canvas do MACD tick (`--macd-altura-tick`). |
| `frontend_web/estudos_chart.js` | Etiquetas de ordem na lateral esquerda com **triângulo** (compra/venda) apenas em entradas e **ponto neutro** para Stop/TP/PARCIAL/exaustão; fonte maior e mais legível. |
| `core_engine/indicadores/macd.py` (+ `__init__.py`) | Novo módulo MACD 12/26/9 em bps: `MACDCalculator` (incremental, serializável, deadzone, validade por idade) e `macd_fechamentos` (estático). |
| `core_engine/ponte_macos.py` | Modo sombra **F0** do MACD por tick (mid bid/ask), com estado persistido no Redis, TTL e comparação com o histograma M1 (`macd_tick`, `macd_comparacao` no payload). **Não alimenta ordens.** |
| `backend_api/main.py` | `/api/status` agora retorna `ativos_padrao` do perfil (B3 lê `EXECUTOR_ATIVOS` do `.env.b3`; Forex usa `ATIVOS_MONITORADOS`). |
| `.env.example` | Novas variáveis do MACD sombra (`PONTE_MACD_SHADOW_*`). |
| `scripts/iniciar_app.ps1` | Confere o caminho completo do `terminal64.exe` (Tickmill x XP) para não confundir os terminais ao abrir o MT5 Forex. |
| `scripts/iniciar_tudo.ps1` | Novo orquestrador com modos `Forex`, `B3`, `Ambos` (abre o MT5 XP no B3/Ambos e chama `iniciar_b3.ps1`/`iniciar_app.ps1`). |
| `tests/test_indicador_macd.py` | Testes do módulo MACD (warmup, tendências, deadzone, expiração, serialização, viradas, equivalência com cálculo estático). |
| `AVALIACAO_B3_AI_TRADER.md` | Avaliação técnica do repositório (pontos fortes, riscos A1–A3/M1–M6/B1–B6, plano P0–P2). |
| `DOC_INDICADOR_MACD.md` | Documentação completa do MACD, usos, painéis e modo sombra. |
| `MELHORIAS_ESTRUTURA_VISUALIZACAO_MACD.md` | Proposta de evolução (módulo de indicadores, estado persistido, enxugar executor, MACD em ticks). |
| `HANDOFF_ESTRATEGIAS_22_12_2026.md` | Este documento. |

Atalhos na área de trabalho (criados/atualizados): `B3 AI Trader - Iniciar` (Forex), `B3 AI Trader B3 - Iniciar` (`-NoProfile`), `B3 AI Trader - Iniciar Tudo` (menu), `B3 AI Trader - Iniciar Ambos` (`iniciar_tudo.ps1 -Modo Ambos`), `Parar` (Forex) e parar B3.

---

## 6. Métricas e observações do MACD sombra por tick (F0)

- Configurado na ponte por `PONTE_MACD_SHADOW_TICKS=1` (default ligado), `DEADZONE_BPS=0.1`, `MIN_AMOSTRAS=60`, `MAX_AGE_S=15.0`, `TTL_S=900`, `SALVO_S=5.0`.
- Redis (DB do perfil): `b3:indicadores:macd:shadow:state` (hash por ativo) e `b3:indicadores:macd:shadow` (snapshot por ativo). Em B3 (DB1) essas chaves já existem (`b3:indicadores:macd:shadow:state`).
- Payload de telemetria por ativo ganhou `macd_tick` e `macd_comparacao`.
- Ainda **não** promovido para decisão; a próxima conversa deve medir taxa de `concorda=false`, viradas por hora e latência tick × M1 antes de qualquer uso em ordens.

---

## 7. Pendências e backlog sugerido para a conversa de estratégias

### 7.1 Estratégia (prioridade alta)

1. **MACD_ZERO em B3:** revisar o stop de segurança (distância em pontos/bricks por ativo) e o filtro `HIST_MIN_BPS=0.8`; hoje há entradas que morrem em segundos em `WDOF27` e `WING27`. Levantar win rate, payoff e tempo médio em posição por ativo nas decisões e deals reais do MT5 antes de mudar parâmetro ao vivo.
2. **Giro Hedge em `WDOF27`:** decidir ativação (o `.env.b3` já tem brick/gain/tol base; `EXECUTOR_GIRO_ATIVOS=WING27` o deixa de fora) e revisar filtro de exaustão/MACD do Giro na B3 (`EXECUTOR_GIRO_MACD_FILTRO=0`).
3. **Forex:** revisar resultado do dia (`-US$ 366,59` realizado; 615 negócios) por ativo × origem; verificar se o filtro MACD do Giro e o bloqueio de absorção estão ajudando ou cortando trades bons; revisar `max_por_lado`, bricks e stop de emergência por ativo.
4. **Modo sombra F0 → F2:** medir concordância tick × M1 e latência nos dois perfis; só então propor uso do MACD tick como filtro/entrada.
5. **Custo e comissão:** PnL mostrado hoje é bruto (comissão 0 nos negócios); confirmar se a corretora cobra comissão e incorporar na análise de rentabilidade.

### 7.2 Operação e painel (pontos abertos)

6. **Espelhamento de ordens no app web:** o usuário reportou "as ordens não estão sendo espelhadas no app web". Na verificação desta data, no navegador do usuário (Edge, WDOF27) e no painel de teste:
   - `WING27` exibiu linhas/etiquetas corretas (`GIRO C 3/3 PM`, `PARCIAL PM C (3/3)`, entrada/STOP/TP do MACD).
   - `WDOF27` mostrou a etiqueta da última decisão MACD (`MACD V hh:mm:ss`), mas as ordens MACD duram poucos segundos e saem por stop; quando não há posição aberta não há linha de posição.
   - **Lacuna real encontrada no código:** os painéis extras do multi-gráfico (`desenharExtra` em `app.js`) não desenham ordens/etiquetas — só o gráfico principal recebe `atualizarLinhasOrdensGrafico`. Confirmar com o usuário se é isso que ele espera antes de implementar.
7. **Configuração de risco da B3:** está apenas no Redis DB1 (salva às 09:22). Considerar rotina de backup ou salvar pelo painel e documentar valores; sem ela o robô volta a `robo_ativo=false`.
8. **Teste ponta a ponta do atalho `Iniciar Ambos`** ainda não foi feito para não derrubar as sessões ativas; validar em janela segura.
9. **Itens já listados em `CONSOLIDACAO_PROJETO.md` §14:** recompilar/recarregar `PonteMacB3.mq5` para ativar `ponte_cmd_mae_<ativo>.txt`; acompanhar MACD pós-filtros; avaliar stop de 2→3–5 blocos/ATR em backtest; rodar Kaggle/backtest com dados pós-filtro.
10. **Itens da avaliação técnica (`AVALIACAO_B3_AI_TRADER.md`)** para quando sair do uso local: API com token obrigatório fora de localhost e WS autenticado; `requirements-engine.txt` (redis, python-dotenv, httpx, tzdata, MetaTrader5); decidir destino do TimescaleDB (não usado); quebrar módulos grandes; testes para ponte/WS/endpoints de comando; clamp de volume/stops no EA.

### 7.3 Dados e ferramentas para começar a análise

- `GET http://127.0.0.1:8000/api/operacoes?limit=500` e `GET http://127.0.0.1:8001/api/operacoes?limit=500` → `decisoes`, `abertas`, `estatisticas`, `mt5_posicoes`, `giro`.
- Redis DB0/DB1: `b3:mt5:posicoes`, `b3:executor:giro`, `b3:estado:telemetria`, `b3:config:risco`.
- `dados/historico_pnl_diario.json` (Forex) e `dados/historico_pnl_diario_b3.json` (B3); caminhos em `dados/caminhos/` e `dados/caminhos_b3/`.
- Scripts auxiliares: `scripts/estado_atual.py`, `scripts/diagnostico_operador.py`, `scripts/verificar_telemetria.py`, `scripts/ler_log_mt5.py`, `scripts/backtest_macd*.py`, `exportar_para_kaggle.py`, `scripts/rodar_no_kaggle.py`.
- Logs úteis da manhã (22/12): `logs/executor_b3.err.log` (ordens, stops, reconciliação), `logs/backend_b3.log` (requests), `logs/ponte_b3.err.log` (telemetria).
- Validação de scripts: `node --check frontend_web/app.js frontend_web/estudos_chart.js`, `python -m py_compile ...`, `python -m pytest tests/test_indicador_macd.py -q` (pytest precisa de `tzdata` no Windows).

---

## 8. Referências

- `CONSOLIDACAO_PROJETO.md` — visão estrutural completa (20/12/2026), regras, arquitetura, MACD, Giro, Redis, variáveis, operação, Kaggle e pendências antigas.
- `DOC_INDICADOR_MACD.md` — MACD detalhado (cálculo, filtros, estratégia `MACD_ZERO`, painéis, sombra tick).
- `HANDOFF_OTIMIZACAO_ESTRATEGIAS_18_12_2026.md` — calibração por ativo de 18/12 (base para comparar evolução).
- `AVALIACAO_B3_AI_TRADER.md` — avaliação técnica e plano P0–P2.
- `MELHORIAS_ESTRUTURA_VISUALIZACAO_MACD.md` — proposta de melhorias de estrutura/visualização/MACD tick.
- `CHANGES.md`, `CONVERSA.md`, `HANDOFF_DADOS_MERCADO.md`, `HANDOFF_EVOLUCOES_17_12_2026.md` — histórico.
- Repositório: `https://github.com/Mac101068/b3-ai-trader` (branch `main`).
