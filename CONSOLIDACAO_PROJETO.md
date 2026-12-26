# Consolidação do Projeto — B3 AI Trader

> **Data desta consolidação:** 20/12/2026  
> **Repositório:** `https://github.com/Mac101068/b3-ai-trader` (branch `main`)  
> **Pasta local de referência:** `C:\Users\Lucas\.config\freebuff-desktop\local-projects\136541f9-fcc1-4b51-854b-a41c700ff39f`  
> **Python usado no Windows:** `C:\Users\Lucas\AppData\Local\Programs\Python\Python312\python.exe`

Este documento consolida a visão geral do projeto, a arquitetura vigente, as regras operacionais, a estratégia MACD, as rotinas de execução e os pontos ainda pendentes. Os documentos datados (`HANDOFF_*.md`) continuam úteis como histórico detalhado de cada etapa.

---

## 1. Resumo executivo

O **B3 AI Trader** é um sistema de trading automatizado com:

- **Painel web** em HTML/JavaScript (`frontend_web/`) com gráfico em lightweight-charts, estudos vetoriais, telemetria, operações, risco e configuração de ativos.
- **Backend FastAPI** (`backend_api/main.py`) que serve o painel, expõe APIs REST/WebSocket e integra Redis, PostgreSQL/TimescaleDB e leitura de dados do MT5.
- **Ponte de mercado** (`core_engine/ponte_macos.py`) que calcula microestrutura, indicadores e publica telemetria nos canais Redis.
- **Executor** (`core_engine/executor.py`) que aplica as estratégias, controla posições simuladas, envia comandos ao EA do MT5, reconcilia posições reais e registra PnL/decisões.
- **Giro Hedge Renko** (`core_engine/giro_renko.py`) para operações em blocos Renko com hedge, preço médio e TP unificado.
- **EA unificado MT5** (`mql5_bridge/PonteMacB3.mq5`) que lê arquivos de comandos, executa ordens na conta DEMO, transmite book/telemetria e aceita gestão de SL/TP.
- **Pipeline Kaggle** (`exportar_para_kaggle.py`, `scripts/rodar_no_kaggle.py`, `kaggle/`) para exportar dados e rodar otimizações na nuvem.
- **Scripts operacionais** (`scripts/`) para iniciar/parar perfis, diagnosticar estado, validar reentrada/stop e gerar relatórios.

### Regra de segurança principal

**Nunca operar conta real.** Todo o fluxo é travado para contas DEMO. Credenciais, tokens e arquivos `.env`/`.env.b3` nunca são impressos nem versionados.

---

## 2. Regras obrigatórias

1. **Contas DEMO somente**
   - Forex/Ouro/Cripto (Tickmill): conta DEMO `25408677`, moeda `USD`, `HEDGING`.
   - B3 (XP Investimentos): conta DEMO `50534540`, moeda `BRL`, `HEDGING`.
   - O EA possui whitelist DEMO e o executor bloqueia contas reais antes de qualquer envio.
2. **Segredos**
   - `.env`, `.env.b3`, tokens e credenciais ficam fora do Git.
   - Nunca imprimir valores de senhas, tokens ou chaves em logs, respostas ou commits.
3. **Git**
   - Repositório remoto: `origin` = `https://github.com/Mac101068/b3-ai-trader.git`.
   - Branch de trabalho: `main`.
   - Commits devem descrever o motivo da mudança; `git push` somente quando o usuário pedir explicitamente (neste ciclo, o usuário autorizou atualizar o GitHub).
4. **Idioma e postura operacional**
   - Responder em português do Brasil, de forma curta e direta.
   - Alterações de código devem ser verificadas com o menor teste útil (`py_compile`, checagem de endpoint/estado, validação ao vivo em DEMO quando aplicável).

---

## 3. Arquitetura e fluxo de dados

```
MT5 (Tickmill DEMO 25408677)          MT5 (XP DEMO 50534540)
        │                                      │
        └──────────────┬───────────────────────┘
                       │ ponte_cmd_<ativo>.txt / ponte_cmd_mae_<ativo>.txt
                       │ MQL5/Files (EA PonteMacB3.mq5)
                       ▼
              core_engine/ponte_macos.py
              - coleta ticks, book, velas M1
              - calcula microestrutura e MACD 12/26/9 (histograma)
              - publica em b3:canal:telemetria / b3:canal:comandos
                       │
                       ▼
              Redis local (127.0.0.1:6379)
              - canais pub/sub
              - estado de telemetria, posições MT5, executor, decisões
              - perfis isolados por DB (DB0 Forex/Ouro/Cripto; DB1 B3)
                       │
                       ▼
              core_engine/executor.py
              - estratégia MACD_ZERO (ordem mãe)
              - Telemetria/Absorção (demais ativos)
              - coordena core_engine/giro_renko.py
              - envia comandos ao EA e reconcilia posições MT5
              - registra PnL, decisões, bloqueios e cooldowns
                       │
                       ▼
              backend_api/main.py (FastAPI :8000 / :8001)
              - /api/operacoes, /api/mt5/posicao/fechar, /api/configuracao/*
              - WebSocket e painel frontend_web/
```

### Componentes principais

| Arquivo | Responsabilidade |
|---|---|
| `core_engine/executor.py` | Motor de execução: estratégias, estado de posições, ordens MT5, reconciliação, contabilidade, bloqueios e cooldowns. |
| `core_engine/ponte_macos.py` | Ponte de mercado: velas M1, book, microestrutura e indicadores (MACD clássico 12/26/9 sobre fechamentos M1). |
| `core_engine/giro_renko.py` | Giro Hedge Renko: blocos, hedge, preço médio, TP unificado, filtros por ativo e filtro MACD. |
| `core_engine/injetor_cripto.py` | Injetor opcional de cripto para BTCUSD. |
| `core_engine/caminhos_mt5.py` | Descoberta automática da pasta `MQL5\Files` e terminal MT5 do perfil. |
| `mql5_bridge/PonteMacB3.mq5` | EA MT5 unificado: comandos em arquivo/socket, ordens DEMO, book DOM, trailing/BE e proteções. |
| `backend_api/main.py` | API REST/WebSocket, endpoints de operações, configuração e gestão de posição. |
| `frontend_web/index.html` | Painel de 7 páginas, gráfico, telemetria, operações, configuração, badges e rótulos. |
| `frontend_web/estudos_chart.js` | Ferramentas vetoriais do gráfico, régua, linhas, Fibonacci, retângulo etc. |
| `exportar_para_kaggle.py` | Exportação de caminhos, deals, ticks e snapshots para o dataset privado do Kaggle. |
| `scripts/rodar_no_kaggle.py` | Envio do dataset e execução do notebook no Kaggle. |
| `scripts/iniciar_app.ps1`, `scripts/iniciar_b3.ps1` | Atalhos de inicialização dos perfis Forex e B3. |

---

## 4. Perfis operacionais

| Recurso | Perfil Forex/Ouro/Cripto (Tickmill) | Perfil B3 (XP) |
|---|---|---|
| Painel web | `http://127.0.0.1:8000` (rota `/forex`) | `http://127.0.0.1:8001` (rota `/b3`) |
| Ambiente | `.env` | `.env.b3` |
| Moeda | `USD` (`US$`) | `BRL` (`R$`) |
| Redis | DB `0`, canais `b3:canal:*` | DB `1`, canais `b3xp:canal:*` |
| Terminal MT5 | `C:\Program Files\Tickmill MT5 Terminal\terminal64.exe` | `C:\Program Files\MetaTrader 5 Terminal\terminal64.exe` |
| Conta DEMO | `25408677` | `50534540` |
| Ativos principais | `BTCUSD` (MACD), `XAUUSD`, pares Forex e `USTEC` | `WING27`, `WDOF27` |
| Estado da execução | `EXECUTOR_ENVIAR_MT5=1` (DEMO ativa) | `EXECUTOR_ENVIAR_MT5=1` (DEMO ativa) |
| Histórico diário | `dados/historico_pnl_diario.json` | `dados/historico_pnl_diario_b3.json` |
| Caminhos | `dados/caminhos/` | `dados/caminhos_b3/` |

> Observação: as calibrações detalhadas de cada ativo (bricks, lotes, filtros, BE/TS) estão nos handoffs datados e nas variáveis de ambiente de cada perfil. Este documento foca na consolidação estrutural e nas regras MACD implementadas até 20/12/2026.

---

## 5. Estratégia MACD (`MACD_ZERO`)

### 5.1 Indicador

- **MACD clássico 12/26/9** calculado sobre os **fechamentos das velas M1**.
- O valor é normalizado em **bps**:
  - `EMA rápida` = 12 períodos; `EMA lenta` = 26 períodos.
  - `macd_bps = (EMA12 - EMA26) / preço * 10000`.
  - `sinal = EMA9(macd_bps)`.
  - `histograma = macd_bps - sinal`.
- Tanto a ponte (`indicador_direcao` em `ponte_macos.py`) quanto o gráfico (`macdAproximadoDasBarras` em `frontend_web/index.html`) usam a mesma série de fechamentos M1. O campo usado pela estratégia é `direcao_macd` (histograma), **nunca** a linha `macd`.

### 5.2 Ordem mãe

A estratégia `MACD_ZERO` é a **ordem mãe/principal** dos ativos configurados em `EXECUTOR_MACD_ZERO_ATIVOS` (padrão: `BTCUSD`).

- **Independência**: entra independentemente do Giro, do limite de posições abertas e dos contratos já executados pelo Giro.
- **Lote próprio**: `EXECUTOR_MACD_ZERO_LOTE` (padrão `0.5`).
- **Magic principal**: usa o magic principal do ativo (`g_magic`, observado em BTCUSD como `20260554`), separado do magic do Giro (`g_magic_giro = g_magic + 500000`, observado como `20760554` em BTCUSD).
- **Entrada a mercado** no fechamento da vela M1:
  - **COMPRA** somente com histograma atual positivo (`hist > 0`) e barra anterior positiva.
  - **VENDA** somente com histograma atual negativo (`hist < 0`) e barra anterior negativa.
- **Sem TP** (`alvo = 0`).
- **Stop de segurança**: `MACD_STOP_TICKS` blocos Renko além do candle do sinal (padrão `2` blocos; `EXECUTOR_MACD_STOP_TICKS=2`). Em compra: mínima do candle do sinal menos o afastamento; em venda: máxima mais o afastamento.
- **Saída na linha zero**: fecha quando o histograma cruza contra a posição.
- **Sem BE/trailing/cooldown genérico** para `MACD_ZERO`.
- **Comandos**: comandos da ordem mãe são gravados no início do arquivo `ponte_cmd_<ativo>.txt`; comandos do Giro continuam anexados ao final. O EA também aceita o arquivo dedicado `ponte_cmd_mae_<ativo>.txt` para separação física (ver pendências).
- **`ZERAR`**: fecha somente posições do magic principal, preservando o Giro.

### 5.3 Filtro mínimo aplicado em 20/12/2026

Objetivo: reduzir saídas em segundos e perdas por whipsaw, mantendo o bloqueio de reentrada.

1. **Força mínima do histograma na entrada** (`EXECUTOR_MACD_HIST_MIN_BPS`, padrão `0.5` bps):
   - Exige `|hist_anterior| >= 0.5` **e** `|hist_atual| >= 0.5` no momento da entrada.
   - Sinais fracos perto da linha zero são ignorados com o registro:
     `IGNORADO ativo=... estrategia=MACD_ZERO motivo=hist_fraco hist_ant=... hist=... min=0.5000`.
2. **Saída na linha zero confirmada por barra M1 fechada** (`EXECUTOR_MACD_SAIDA_BARRA_FECHADA`, padrão `1`):
   - O executor guarda o histograma do fechamento da barra M1 anterior (`_macd_hist_fechado`).
   - A saída por `macd_zero` só ocorre quando esse histograma fechado cruza contra a posição.
   - O stop de segurança continua valendo a todo instante, inclusive dentro da barra.

### 5.4 Fechamento manual pelo `X` — corrigido em 20/12/2026

Fluxo do botão `X` no gráfico (`POST /api/mt5/posicao/fechar` → `FECHAR_TICKET_MT5` no executor):

1. O executor envia a ordem de fechamento a mercado para o ticket no MT5, somente em conta DEMO.
2. Após o fechamento, consulta o histórico real de deals com `mt5.history_deals_get(position=ticket)` e usa o **preço do deal de saída** (`entry` 1/2/3, último por tempo) como preço efetivo.
3. A posição simulada é fechada com esse preço real, com `aplicar_slippage=False`, evitando dupla contagem de slippage.
4. Ao fechar manualmente (`motivo="zerar_operador"`) uma posição `MACD_ZERO`, o executor grava um **bloqueio de reentrada no mesmo lado** por `EXECUTOR_MACD_BLOQUEIO_MANUAL_S` (padrão `300` segundos).
   - O lado oposto continua permitido.
   - O bloqueio é registrado no log com `motivo=bloqueio_manual`.
   - O bloqueio não é aplicado quando a saída é automática por linha zero ou stop.

### 5.5 Reconciliação e classificação

- A reconexão/reconciliação de posições MT5 considera `origem` em `{"TELEMETRIA", "MACD"}`. Sem isso, posições MACD eram tratadas como fechadas após ~8s e novas ordens se acumulavam.
- O Giro (`giro_renko.py`) trata `MACD` como origem não manual.
- O frontend (`index.html`) trata `MACD` como origem não manual, exibe selo `MACD`, etiqueta `MACD C/V`, linha pontilhada de ordem mãe recente, resumos por origem e badges nas operações/decisões.

### 5.6 Diagnóstico de desempenho que motivou os filtros

Amostra de 109 deals fechados no MT5 (magic principal, BTCUSD, 19–20/12/2026):

- Resultado: **8 ganhos / 101 perdas** (7,3% de acerto), PnL **-US$ 515,76** (19/12: -US$ 314,76; 20/12: -US$ 201,00).
- Ganho médio: **+US$ 13,41**; perda média: **-US$ 6,17**; fator de lucro aproximado: **0,17**.
- **66 fechamentos em menos de 10s**, todos perdas, somando **-US$ 143,34**.
- **11 fechamentos entre 300s e 900s**, todos perdas, somando **-US$ 198,00**.
- Vendas: 64 negócios, **-US$ 358,39** (4 acertos); compras: 45 negócios, **-US$ 157,37** (4 acertos).

Na amostra de 55 pares entrada/saída das decisões internas, o filtro de `|hist| >= 0,5 bps` reduziria de 55 para 20 operações e cortaria a soma de bps de `-147,83` para `-56,90`. A confirmação por barra fechada ataca diretamente a causa das saídas em segundos (ruído de tick).

---

## 6. Giro Hedge Renko e filtro MACD

Arquivo: `core_engine/giro_renko.py`.

- Estratégia `hedge_b3` com blocos Renko, hedge por lado, preço médio e TP unificado.
- Suporta overrides individuais por ativo via variáveis `EXECUTOR_GIRO_HEDGE_BRICK_<ATIVO>`, `EXECUTOR_GIRO_HEDGE_ESPACO_BRICKS_<ATIVO>`, `EXECUTOR_GIRO_HEDGE_MAX_LADO_<ATIVO>` e `EXECUTOR_GIRO_FILTRO_EXAUSTAO_<ATIVO>`.
- Reconciliação automática Giro interno × posições MT5 com magic `g_magic_giro`.
- Filtro de exaustão por topo/fundo estrutural de 20m (quando habilitado).
- **Filtro MACD aplicado em 20/12/2026**:
  - `_macd_permite(lado, payload)`: compra somente com `direcao_macd > 0`; venda somente com `direcao_macd < 0`; se o campo não existir, não bloqueia.
  - Aplicado tanto na abertura principal do Giro quanto em cada perna (`_abrir_perna`).
  - Bloqueios contabilizados em `bloqueios_macd_compra`, `bloqueios_macd_venda`, `bloqueios_macd` e evento `BLOQ_MACD_<LADO>` com `motivo="macd_contrario"`.
- `_eh_pos_manual` agora considera `{"GIRO", "TELEMETRIA", "MACD"}` como não manuais.

---

## 7. EA MT5 (`PonteMacB3.mq5`) e comandos

- EA unificado para Tickmill e XP, com whitelist DEMO.
- Leitura de comandos por arquivo:
  - `ponte_cmd_<ativo>.txt`: Giro, Telemetria e ordem mãe no mesmo arquivo (comandos da ordem mãe gravados no início).
  - `ponte_cmd_mae_<ativo>.txt`: suporte novo para separar fisicamente os comandos da ordem mãe.
- Consumo atômico via `FileMove` para `.proc_<token>.txt`, evitando leitura duplicada.
- O suporte a `ponte_cmd_mae_` foi compilado no fonte, mas a instância atualmente anexada ao gráfico do MT5 ainda é a versão antiga; é necessário recarregar/recompilar o EA no gráfico para usar a separação física total.
- Recursos do EA: ordens a mercado/limitadas, proteção por SL/TP, `TRADE_ACTION_SLTP`, book DOM dos 5 melhores níveis, transmissão de telemetria e `ZERAR` por magic.
- `ZERAR` do executor fecha apenas posições do magic principal; posições `GiroHedge` são preservadas.

---

## 8. Backend e frontend

### APIs principais

- `GET /api/operacoes?limit=...` → `{decisoes, abertas, estatisticas, mt5_posicoes, giro, servidor_em}`.
- `POST /api/mt5/posicao/fechar` → solicita fechamento de ticket/posição pelo gráfico (fluxo `X`, 100% DEMO).
- `POST /api/mt5/posicao/sltp` → ajuste de SL/TP de posição MT5.
- `GET /api/configuracao/ativos` e `POST /api/configuracao/ativo` → configuração operacional por ativo.
- `POST /api/configuracao/renko` e `POST /api/configuracao` → calibração de parâmetros.
- `GET /api/status` → teste básico de saúde.

### Frontend

- Página principal com gráfico lightweight-charts, bloco Renko visual desvinculado do robô, linha pontilhada da ordem mãe MACD, selos de origem e resumos por origem.
- Páginas: Gráfico, Telemetria, Configuração dos Ativos, Painel & Risco, Operações, Eficiência e Camadas.
- Gestão interativa de posições: arrastar SL/TP e botão `X` com confirmação em dois cliques.
- Cache do indicador MACD por barras 12/26/9 (cache v2); após mudanças no frontend, recarregar o navegador com cache limpo se necessário.

---

## 9. Redis e chaves relevantes

- **Forex/Ouro/Cripto (DB 0)**: canais `b3:canal:*`; chaves principais:
  - `b3:mt5:posicoes` (snapshot das posições MT5)
  - `b3:executor:abertas` (posições simuladas/rastreadas pelo executor)
  - `b3:executor:decisoes:ativo:BTCUSD` (lista de decisões)
  - `b3:estado:telemetria` (snapshot de telemetria/indicadores)
- **B3 (DB 1)**: canais `b3xp:canal:*`; chaves equivalentes com prefixo do perfil B3.
- `b3:executor:abertas` pode ser hash dependendo do estado/versão; verificar o tipo antes de ler (`HGETALL` vs `GET`).
- `b3:estado:telemetria` guarda o último payload por ativo, incluindo `direcao_macd`, `last`, `bar1m` etc.

---

## 10. Variáveis de ambiente relevantes

Nomes documentados sem valores secretos; configurar em `.env`/`.env.b3` (não versionados):

| Variável | Função | Padrão atual |
|---|---|---|
| `REDIS_URL` | URL do Redis local | `redis://127.0.0.1:6379/0` |
| `EXECUTOR_ENVIAR_MT5` | Habilita envio real de ordens à conta DEMO | `1` nos perfis ativos |
| `EXECUTOR_CONTA_DEMO` | Login esperado da conta DEMO | definido por perfil |
| `EXECUTOR_MACD_ZERO_ATIVOS` | Ativos da ordem mãe MACD | `BTCUSD` |
| `EXECUTOR_MACD_ZERO_LOTE` | Lote da ordem mãe MACD | `0.5` |
| `EXECUTOR_MACD_STOP_ZERO` | Liga/desliga saída na linha zero | `1` |
| `EXECUTOR_MACD_STOP_TICKS` | Blocos Renko do stop de segurança | `2` |
| `EXECUTOR_MACD_HIST_MIN_BPS` | Força mínima do histograma para entrada | `0.5` |
| `EXECUTOR_MACD_SAIDA_BARRA_FECHADA` | Exige barra M1 fechada para saída na linha zero | `1` |
| `EXECUTOR_MACD_BLOQUEIO_MANUAL_S` | Bloqueio de reentrada no mesmo lado após X manual | `300` |
| `EXECUTOR_GIRO_MODO` | Modo do Giro (`hedge_b3` etc.) | definido por perfil |
| `EXECUTOR_GIRO_ATIVOS` | Ativos habilitados no Giro | definido por perfil |
| `EXECUTOR_GIRO_HEDGE_MAX_LADO` | Máximo de pernas por lado | `5` (calibração vigente) |
| `EXECUTOR_GIRO_HEDGE_ESPACO_BRICKS` | Espaçamento em bricks | `2.0` (calibração vigente) |
| `EXECUTOR_GIRO_HEDGE_BRICK_<ATIVO>` | Brick Renko por ativo | definido por perfil |
| `PONTE_DIR_MT5` | Força pasta `MQL5\Files` | descoberta automática |
| `PONTE_SCORE_MINIMO` | Score mínimo da Telemetria | `60` |
| `PONTES`/`PONTE_*` | Parâmetros da ponte de microestrutura | conforme `.env` |

> Consulte `.env` e `.env.b3` localmente para os valores efetivos de cada perfil. Nunca copie esses arquivos para o repositório.

---

## 11. Operação, logs e comandos úteis

### Iniciar

- **Forex/Ouro/Cripto**: `scripts/iniciar_app.ps1` ou subir Redis, backend e depois:
  ```powershell
  python -u core_engine/ponte_macos.py
  python -u core_engine/executor.py
  ```
- **B3**: `scripts/iniciar_b3.ps1` (usa `.env.b3`, Redis DB 1 e backend na porta 8001).
- O painel fica em `http://127.0.0.1:8000` (Forex) e `http://127.0.0.1:8001` (B3).

### Logs e diagnóstico

- Logs do executor: saída do processo em background (`codebuff-process-*` no temp) ou `logs/` quando redirecionado.
- Logs do MT5 ficam em `MQL5\Logs\YYYYMMDD.log` (UTF-16LE; converter com `iconv -f UTF-16LE -t UTF-8`).
- Verificação rápida de estado:
  - `GET http://127.0.0.1:8000/api/operacoes?limit=500`
  - `GET http://127.0.0.1:8000/api/status`
  - Redis: `b3:mt5:posicoes`, `b3:executor:abertas`, `b3:estado:telemetria`.
- Scripts de apoio: `scripts/estado_atual.py`, `scripts/diagnostico_operador.py`, `scripts/verificar_telemetria.py`, `scripts/ler_log_mt5.py`, `scripts/validar_*`.

### Limpeza manual de ordens órfãs (`ZERAR`)

Para acionar o `ZERAR` diretamente pelo EA (fecha somente posições do magic principal, preservando o Giro):

1. Abrir `ponte_cmd_BTCUSD.txt` na pasta `MQL5\Files` do terminal correspondente.
2. Inserir `ZERAR` no início do arquivo, preservando as linhas existentes.
3. O EA consome o arquivo e executa em ~1s; conferir o log do EA (`ZERAR executado: N posicao(oes) fechada(s)`).

---

## 12. Pipeline Kaggle

- Dataset privado: `projetoquant/b3-ai-trader-kaggle`.
- Notebook: `kaggle/otimizar_forex_kaggle.ipynb`.
- Exportação (`exportar_para_kaggle.py`):
  - Exporta caminhos, deals MT5 e ticks reais por símbolo.
  - Em 20/12/2026 foi ajustada a exportação de ticks para tentar **hoje e recuar até 4 dias** até encontrar um pregão válido com pelo menos 200 ticks (evita falha em fim de semana/madrugada sem mercado).
- Execução (`scripts/rodar_no_kaggle.py`):
  - Passou a registrar a versão anterior do dataset e aguardar a nova versão ficar `ready` antes de iniciar o notebook, evitando usar versão antiga em cache.
- Saídas salvas em `logs/kaggle_output/`.

---

## 13. Consolidação das mudanças recentes (após `58167a9`)

Arquivos modificados nesta consolidação, ainda sem commit antes desta atualização:

| Arquivo | Mudança principal |
|---|---|
| `core_engine/executor.py` | MACD clássico via `direcao_macd`; ordem mãe `MACD_ZERO` independente, lote 0.5; stop 2 blocos; sem TP; saída confirmada por barra fechada; filtro mínimo 0.5 bps; bloqueio de reentrada após X; preço real do deal no fechamento X; reconciliação `{"TELEMETRIA","MACD"}`; classificação MACD em PnL/decisões; comandos MAE no início do arquivo. |
| `core_engine/ponte_macos.py` | `indicador_direcao` substituído por MACD clássico 12/26/9 sobre fechamentos M1 (mesma série do gráfico). |
| `core_engine/giro_renko.py` | Filtro MACD (`_macd_permite`) em entradas/pernas do Giro, contadores de bloqueio e `MACD` como origem não manual. |
| `frontend_web/index.html` | MACD por barras 12/26/9, cache v2, selo `MACD`, etiqueta persistente `MACD C/V`, linha da ordem mãe, badges e resumos por origem. |
| `mql5_bridge/PonteMacB3.mq5` | Suporte a `ponte_cmd_mae_<ativo>.txt` com refatoração do consumo atômico de arquivos. |
| `exportar_para_kaggle.py` | Fallback de ticks para o último pregão válido (até 4 dias atrás). |
| `scripts/rodar_no_kaggle.py` | Espera pela indexação da nova versão do dataset antes de rodar o notebook. |
| `CONSOLIDACAO_PROJETO.md` | Este documento mestre. |

### Validações já realizadas

- `py_compile` passou em `core_engine/executor.py` após as alterações.
- Executor reiniciado com sucesso; estado carregado com posição aberta preservada.
- Validação ao vivo de 19/12: venda MACD de 0,5 lote (ticket `404372033`) permaneceu aberta por ~5 min sem duplicar e foi fechada pelo gráfico às 09:00:55; decisão registrada como `zerar_operador` (+22,9 bps no espelho simulado à época).
- Correção de reconciliação: 9 vendas órfãs (4,5 lotes) foram fechadas com `ZERAR` às 08:54 de 19/12, preservando o Giro.
- Consulta ao histórico MT5 confirmou para o ticket `404372033` os deals de entrada `47197.5` e saída `47093.5` (`FecharGrafico`, lucro US$ 52,00), validando a leitura do preço real do deal.
- Em 20/12 às 16:56, o novo filtro ignorou uma entrada fraca ao vivo: `hist_ant=0.5685`, `hist=0.3613`, mínimo `0.5`, registrando `motivo=hist_fraco`.

### O que ainda não foi observado ao vivo

- Uma saída por **linha zero confirmada por barra fechada** em posição real DEMO (o filtro de entrada já foi observado; a saída confirmada precisa de um cruzamento de barra com posição aberta).
- O fechamento pelo `X` usando o novo preço de deal em uma nova execução ao vivo (a consulta histórica do deal foi validada; não se fechou a posição aberta atual para não interromper a operação sem solicitação).

---

## 14. Pendências e próximos passos

1. **Recarregar/recompilar `PonteMacB3.mq5` no gráfico do MT5**: o fonte já suporta `ponte_cmd_mae_`, mas a instância anexada ainda é a antiga; sem reload, a separação física do arquivo da ordem mãe não fica ativa no EA em execução.
2. **Acompanhar o MACD com os novos filtros**: coletar amostra de trades após 20/12 e comparar taxa de saídas em segundos, win rate, fator de lucro e PnL por lado (compra/venda).
3. **Avaliar stop de segurança**: o stop atual de 2 blocos foi mantido por ser parte da regra original; se a amostra mostrar stops ruidosos, testar 3–5 blocos ou stop por ATR em backtest antes de alterar ao vivo.
4. **Ajustar o fechamento X para novas origens**: o bloqueio de reentrada e o preço real estão aplicados para `MACD_ZERO`; se outras estratégias passarem a usar o mesmo botão `X` com regras próprias, revisar se o bloqueio deve ser estendido.
5. **Atualizar o `.env.example`** com as novas variáveis MACD quando fizer sentido para novos ambientes (hoje os nomes estão documentados neste `.md`).
6. **Kaggle**: rodar nova exportação/otimização com os dados pós-filtro e comparar com a baseline.

---

## 15. Referências rápidas

- **Documentos históricos**:
  - `HANDOFF_DADOS_MERCADO.md`
  - `HANDOFF_EVOLUCOES_17_12_2026.md`
  - `HANDOFF_OTIMIZACAO_ESTRATEGIAS_18_12_2026.md`
  - `HANDOFF_ESTRATEGIAS_22_12_2026.md`
  - `HANDOFF_AUDITORIA_PARCIAIS_PNL_25_12_2026.md`
  - `CHANGES.md`
  - `CONVERSA.md`
- **Código principal**:
  - `core_engine/executor.py`
  - `core_engine/ponte_macos.py`
  - `core_engine/giro_renko.py`
  - `mql5_bridge/PonteMacB3.mq5`
  - `backend_api/main.py`
  - `backend_api/laboratorio.py`
  - `frontend_web/index.html`
  - `frontend_web/app.js`
  - `frontend_web/estudos_chart.js`
- **Operação**:
  - `scripts/iniciar_app.ps1`, `scripts/parar_app.ps1`
  - `scripts/iniciar_b3.ps1`, `scripts/parar_b3.ps1`
  - `scripts/coletor_laboratorio.py`
  - `scripts/rodar_no_kaggle.py`
- **Repositório**: `https://github.com/Mac101068/b3-ai-trader`

---

## 16. Atualização de 24–25/12/2026 — Aba Laboratório, Coletor e Melhorias no Gráfico

- **Aba "Laboratório" (`backend_api/laboratorio.py`, `backend_api/main.py`, `frontend_web/index.html`, `frontend_web/app.js`):**
  - Endpoint `GET /api/laboratorio` com as regras de saída por ativo (`4` contratos máx., parciais `2 / 1 / 1` + breakeven, metas `+US$ 10` e `+R$ 100` por contrato), medição inicial do Kaggle (`MNQ`, `NQ`, `USTEC`) e cobertura dos 17 ativos do painel.
  - Passo 2 conectado ao Redis (`b3:estado:telemetria`, `b3:historico:velas1m:<ATIVO>`, `b3:config:renko`), calculando bricks Renko, convergência de alta/baixa (%), extensão média das pernas e sugestão de trailing do `USTEC`.
- **Coletor incremental do Laboratório (`scripts/coletor_laboratorio.py`, `dados/laboratorio.csv`):**
  - Converte `dados/caminhos/*.json` e `dados/caminhos_b3/*.json` (`MIN_PONTOS = 10`, leitura `utf-8-sig`) para o CSV com 21 colunas, validado sem duplicação e com reposição incremental (`2.676` operações após o seed de `1.905`).
- **Gráfico e ordens (`frontend_web/estudos_chart.js`, `frontend_web/app.js`):**
  - Arraste de ordens (`ENTRADA`, `SL`, `TP`, `PENDENTE`) com envio paralelo em múltiplas pernas, snap de precisão/tick e correção de captura de ponteiro (`pointerup`/`mouseup` com `capture: true`).
  - Linha de entrada `MAN` sempre sólida (`LS.Solid`) mesmo com Giro no mesmo lado.
  - Linha vertical do cursor (`crosshair`) espelhada na janela do indicador MACD (`desenharSobreposicaoMacd`).
  - Próxima etapa registrada em `HANDOFF_AUDITORIA_PARCIAIS_PNL_25_12_2026.md`: auditoria completa das parciais e do PnL.
