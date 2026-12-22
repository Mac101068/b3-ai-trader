# Avaliação técnica — B3 AI Trader

Data da revisão: 2026-12-22. Escopo: todo o repositório (backend, engine, ponte MT5,
frontend, testes, CI, Docker). A avaliação é de código e arquitetura; não inclui
avalização de performance financeira da estratégia (não há série de resultados em
produção que permita isso).

## 1. Resumo executivo

App de trading automatizado para CFDs/índices/B3 com painel web, executor Python,
ponte para o MetaTrader 5 (EA em MQL5) e agente macro com IA. O projeto é mais
maduro que um protótipo: tem testes verdes, lint limpo, CI, múltiplas camadas de
bloqueio contra conta real e documentação prática de instalação. Os principais pontos
fracos são: (a) a API não exige autenticação por padrão e o WebSocket é aberto;
(b) dependências do `core_engine` não estão declaradas em requirements;
(c) o TimescaleDB do compose não é usado por nenhum código Python;
(d) módulos muito grandes e cobertura de testes com lacunas relevantes.

**Veredito:** adequado para uso local em conta demo com ajustes de segurança;
não está pronto para expor em rede/nuvem ou operar conta real sem endurecimento.

### Notas por dimensão (0–10)

| Dimensão | Nota | Comentário |
|---|---|---|
| Funcionalidade / escopo | 8 | Painel, telemetria, MACD, Renko/Giro Hedge, otimizador, IA macro, injetor de cripto |
| Segurança contra conta real | 8 | Bloqueio em 3 camadas (EA, paths diretos do Python, whitelist de login demo) |
| Segurança da aplicação (API/WS) | 5 | Token opcional e desligado por padrão; `/ws/telemetria` sem auth; frontend não envia token |
| Arquitetura | 6 | Pub/sub via Redis desacoplado e fallback de arquivo; Postgres órfão; módulos monolíticos |
| Qualidade de código | 7 | Ruff limpo, Pydantic, testes verdes; arquivos gigantes, E501 ignorado, estilo esparso |
| Confiabilidade / operações | 6 | Escrita atômica, healthchecks, fallback de arquivo; sem restart/backup/rotação de logs |
| Testes | 6 | 70 testes verdes no núcleo; sem cobertura de ponte, injetor, IA, WS e endpoints de comando |
| Documentação | 7 | README funcional, `.env.example` comentado, docstrings; falta diagrama de arquitetura |
| **Geral** | **~6,8** | Sólido como projeto demo local; endurecimento necessário antes de expor |

## 2. O que o app faz (visão geral)

- `backend_api/main.py` (FastAPI, ~1.510 linhas): API REST + WebSocket de telemetria,
  painel estático servido em `/`, comandos publicados no Redis.
- `core_engine/executor.py` (~3.000 linhas): motor de decisão, posições simuladas,
  envio de ordens por arquivo, SL/TP e fechamento via API MT5, segurança USD
  (break-even/trailing), MACD, controles de cooldown.
- `core_engine/ponte_macos.py` (~1.190 linhas): socket local do EA + análise de
  book/agressão/absorção; publica telemetria no Redis.
- `core_engine/giro_renko.py` (~1.720 linhas): scalper Renko/hedge com estado próprio
  no Redis e magic próprio no MT5.
- `mql5_bridge/PonteMacB3.mq5` (~1.200 linhas): EA que executa ordens no MT5,
  telemetria por socket com fallback de arquivos em `MQL5\Files`.
- `core_engine/injetor_cripto.py`: alimenta telemetria de BTC com trades públicos da Binance.
- `core_engine/cam3_gemini_agent.py`: agente macro (Gemini/OpenAI-compatível/local)
  que escreve o regime de mercado no Redis a cada 5 min.
- `frontend_web/`: painel em JS vanilla + `lightweight-charts`; polling + WebSocket.

Fluxo de dados: MT5/EA → ponte → Redis → executor → comandos (arquivo `.txt` no EA
ou chamada direta MT5) → MT5; backend e painel leem o mesmo Redis.

## 3. Evidência objetiva da revisão

| Verificação | Resultado |
|---|---|
| `pytest` | **70 testes, 100% passando** (após instalar `tzdata`; ver item A2) |
| `ruff check .` | **All checks passed!** |
| `py_compile` dos 6 módulos principais | OK |
| Segredos versionados no git | Nenhum: apenas `.env.example` rastreado; `.env*` no `.gitignore` |
| Commits | 20 commits; árvore com 3 arquivos do frontend modificados e não commitados |
| Arquivos rastreados | 127, sendo 50 capturas PNG; 1 serviço de banco (TimescaleDB) sem cliente no código |

Comando(s) executados na revisão: `python -m pytest -q`, `ruff check .`,
`python -m py_compile ...`, inspeção de `git ls-files` e dos-fontes.

## 4. Pontos fortes

1. **Defesa em profundidade contra conta real.**
   - EA: `InpBloquearReal=true` bloqueia `ACCOUNT_TRADE_MODE_REAL`
     (`PonteMacB3.mq5:523`); whitelist de conta demo (`:531`).
   - Python direto no MT5 (SLTP, fechamento de ticket, TP médio): checa
     `trade_mode == 2` (REAL) e login demo antes de agir (`executor.py:3030`,
     `:3150`, `:4058`).
   - Ordem de entrada bloqueada se `conta_modo == 2` ou login != demo
     (`executor.py:2485`). `EXECUTOR_ENVIAR_MT5` padrão `0` (simulado).
2. **Boas práticas de API:** Pydantic com validação estrita (`models.py`),
   token opcional com `secrets.compare_digest` (tempo constante, `main.py:583`),
   CORS fechado por padrão (`:558`), erros de Redis viram 503/504, endpoints de
   comando validam ticket e preço (`:1430`, `:1458`).
3. **Confiabilidade de comunicação:** escrita atômica com `.tmp` + `os.replace`;
   EA usa `FileMove` para reivindicar o arquivo de comando de forma atômica
   (`PonteMacB3.mq5:304`); socket com fallback automático para arquivos; lock de
   instância única por símbolo no EA; fila limitada no injetor (5.000).
4. **Estratégia com controles de risco:** stop/alvo por ativo, lote equalizado por
   contrato, break-even e trailing em USD por família (`seguranca_usd.py`),
   cooldowns, bloqueio de mesmo lado após stop, stop financeiro, pânico global.
5. **Engenharia de qualidade:** CI no GitHub Actions (ruff + `py_compile` + pytest),
   cache de otimização com lock e TTL de 6h (`main.py:1165`), CPU pesada offloadada
   com `asyncio.to_thread` (`:1176`), fallback gracioso do agente de IA
   (`cam3_gemini_agent.py:281`).
6. **Higiene de segredos:** `.env.*` ignorado; `_ler_env_perfil` remove chaves com
   TOKEN/KEY/SECRET/PASS antes de expor a config (`main.py:686`); URL do Redis
   mascarada no log (`cam3_gemini_agent.py:263`).

## 5. Problemas e riscos por severidade

### Altos

- **A1 — API aberta por padrão e WebSocket sem autenticação.**
  `API_TOKEN` vazio desliga o middleware (`main.py:570`); o backend sobe em
  `0.0.0.0:8000` (`Dockerfile:16`) e `/ws/telemetria` não passa pelo middleware de
  token. Na rede local qualquer máquina pode chamar `/api/controle/panico`,
  `/api/mt5/posicao/fechar` e fechar posições. O frontend também não envia
  `Authorization` em nenhum `fetch` (verificado em `app.js`), ou seja, mesmo
  habilitando o token a UI quebra.
  Impacto: controle do robô sem autenticação caso a porta seja alcançável.

- **A2 — Dependências do `core_engine` não declaradas.**
  `backend_api/requirements.txt` cobre só o backend. O engine usa `redis`,
  `python-dotenv`, `httpx` (`injetor_cripto.py:47`), `zoneinfo` (que no Windows
  exige o pacote `tzdata`), `MetaTrader5` (import lazy, `executor.py:3008`) e
  `google-genai` (opcional). Na prática: no Windows limpo os testes não coletam por
  falta de `tzdata` (reproduzido durante a revisão), e o README manda instalar
  pacotes na mão sem lista. `httpx` só aparece em requirements-dev.

- **A3 — TimescaleDB/PostgreSQL definido mas sem uso.**
  O compose sobe `timescaledb` na porta 5432, mas não há nenhum cliente Python
  (`psycopg`/`asyncpg`/`sqlalchemy`) no código nem nas dependências (busca no
  repositório: zero ocorrências). O estado vive no Redis + JSON em disco. Resultado:
  serviço consumindo recurso, falsa sensação de persistência, e nenhum backup
  documentado do Redis.

### Médios

- **M1 — Guardra de conta no caminho de entrada falha aberta.**
  O bloqueio de ordem em `executor.py:2485` usa `conta_modo` vindo do payload do
  EA; se o campo faltar, `None != 2` passa adiante. A execução final depende do EA,
  que bloqueia no Real, mas o Python deveria checar `mt5.account_info()` ou exigir
  whitelist de login de forma fechada (fail-closed), como já faz nos paths diretos
  de SLTP/fechamento.

- **M2 — Módulos monolíticos.**
  `executor.py` ~3.000 linhas misturando simulação, MT5, risco, MACD, GIRO e
  telemetria; `main.py` ~1.510; `giro_renko.py` ~1.720; `ponte_macos.py` ~1.190.
  Além disso o executor tem uma linha em branco entre cada linha de código, o que
  infla leitura e diffs. O ruff ignora `E501` (linhas longas) no `pyproject.toml:11`.

- **M3 — Cobertura de testes com lacunas relevantes.**
  Os testes verdes cobrem models, helpers do executor, giro, otimizador, segurança
  USD e o middleware de token. Não há testes para `ponte_macos.py` (1.189 linhas),
  `injetor_cripto.py`, `cam3_gemini_agent.py`, o WebSocket, os endpoints de
  fechamento/modificação de posição, nem os paths diretos do MT5. Não há
  `pytest-cov` nem teto de cobertura no CI.

- **M4 — Imagem Docker e compose incompletos.**
  Dockerfile usa `python:3.11-slim` enquanto o CI usa Python 3.12 e o `pyproject`
  mira `py312`; a imagem roda como root; não há `HEALTHCHECK` na imagem; não há
  `.dockerignore`; os serviços do compose não têm `restart: unless-stopped`; o Redis
  fica fora do compose por decisão de documentação, mas sem comando declarado no
  compose não há reprodução one-command.

- **M5 — Validação de volume/preço no EA.**
  `AbrirPosicao` (`PonteMacB3.mq5:540`) não clampa o lote em
  `SYMBOL_VOLUME_MIN/MAX/STEP` nem valida distância mínima de stop
  (`SYMBOL_TRADE_STOP_LEVEL`); `ProcessarComando` converte lote com `StringToDouble`
  sem checar positivo e dentro do passo. O retorno do servidor rejeita, mas falha
  deveria ser validada localmente com log claro.

- **M6 — Frontend de produção com CDN e sem build.**
  Tailwind via `cdn.tailwindcss.com` (`index.html:7`) e fallback do gráfico via
  unpkg (`:11`): depende de internet no momento do carregamento e é anti-padrão em
  produção. `app.js` tem ~5.600 linhas em um único arquivo. Vários `innerHTML` com
  template literal usam strings que vêm do Redis/retorno do broker (ex.
  `app.js:399`, `:1687`, `:1790`); sem escape, um texto com HTML injetaria DOM
  (risco XSS local; baixo impacto por ser uso local de um operador só, mas fácil de
  corrigir com `textContent`/escape).

### Baixos

- **B1 — Repositório com ruído:** 50 capturas PNG commitadas; zip de 34 MB
  (ignorado, mas presente na pasta); 3 arquivos do frontend modificados sem commit;
  ~166 MB de `logs/` e `dados/` locais (ignorados, mas sem política de rotação).
- **B2 — Incoerência de documentação:** `models.normalizar_simbolo` diz que
  recusa ativos fora da lista monitorada, mas desconhecidos passam através
  (`models.py:24`).
- **B3 — Sem rate limiting nem limite de corpo nos endpoints;** o otimizador
  `refresh=1` é disparável por GET sem autenticação (cache ajuda, `main.py:1176`).
- **B4 — Logs sem rotação:** `logs/ponte.err.log` com ~106 mil linhas; não há
  `logging.handlers.RotatingFileHandler` nos processos longos.
- **B5 — Agente de IA:** prompt fixo (bom, sem injeção de dados de mercado no
  prompt), mas sem retry/backoff no provedor externo e sem validação de cota
  financeira do `multiplicador_mao` antes de reduzir/elevar exposição.
- **B6 — Backtest de estratégia disperso em scripts soltos (`scripts/backtest_*`),**
  sem walk-forward, sem relatório de equity curva/drawdown consolidado no código.

## 6. Plano de melhoria priorizado

### P0 — Antes de expor fora de `localhost`

1. Segurança de API:
   - Ligar `API_TOKEN` por padrão quando `host != 127.0.0.1`; exigir token também no
     handshake do `/ws/telemetria`; bind padrão `127.0.0.1` no uvicorn.
   - Frontend: armazenar o token (config local) e enviar `Authorization: Bearer`
     em todos os fetches e no WebSocket; tratar 401 com mensagem clara.
2. Fail-closed na entrada de ordens: checar `mt5.account_info()` direto no caminho
   do executor (ou exigir `conta_modo` presente e != REAL + login no whitelist);
   registrar métrica de bloqueios.
3. Requirements completos: criar `requirements-engine.txt` com `redis`,
   `python-dotenv`, `httpx`, `tzdata`, `MetaTrader5`; extra `requirements-ia.txt`
   com `google-genai`; alinhar Dockerfile para Python 3.12 e usuário não-root.

### P1 — Robustez e manutenibilidade

4. Decidir o PostgreSQL: ou implementar persistência de decisões/equity com
   `asyncpg` ( TimescaleDB é bom para série de ticks), ou remover o serviço do
   compose; adicionar persistência AOF/RDB do Redis e backup documentado.
5. Quebrar os módulos grandes: `mt5_client.py` (chamadas diretas + guardas),
   `risk/` (stop, trailing, break-even, lote), `macd.py`, `giro/`,
   `telemetria_snapshot.py`; remover as linhas em branco redundantes do executor.
6. Testes: cobrir `ponte_macos.py`, `injetor_cripto.py`, WS e endpoints de
   comando; adicionar `pytest-cov` com teto inicial (ex. 60%) no CI.
7. EA: clamp de lote em volume min/max/step; validação de stop level; log de
   retcode com mensagem amigável; validar campos numéricos do arquivo de comando.
8. Frontend: bundle local (vendored vendor já existe para o gráfico); substituir o
   Tailwind Play CDN por CSS estático ou build; escapar valores em `innerHTML`;
   commit das mudanças pendentes.

### P2 — Evolução

9. Observabilidade: logs estruturados com rotação, contadores de ordem/bloqueios,
   alerta de desconexão do EA e de sinais fora do horário.
10. Estratégia: framework de backtest walk-forward com relatório de equity,
    drawdown, win rate e payoff; validar o `multiplicador_mao` da IA em tamanho
    de posição.
11. Higiene do repo: remover PNGs capturas e zips do histórico (ou mover para
    releases externos), adicionar `.dockerignore`, padronizar versão Python única.

## 7. Conclusão

O B3 AI Trader mostra cuidado genuíno com segurança de execução (bloqueio de conta
real, validação Pydantic, atomização de arquivos, testes e CI) e tem funcionalidade
ampla para um robô demo. Os riscos principais hoje não são de lógica de trade, e sim
de **exposição da API**, **declaração de dependências**, **serviço de banco órfão**
e **dívida de modularização**. Com os itens P0–P1 o projeto sai da categoria
"protótipo avançado local" para "sistema demo operável com manutenção previsível".
