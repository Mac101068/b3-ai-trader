# Melhorias propostas — estrutura, visualização e MACD em ticks/pontos

Escopo: evoluir o B3 AI Trader em três frentes: (1) estrutura do motor/backend,
(2) visualização do painel (especialmente o MACD) e (3) viabilidade de substituir
a série M1 do MACD por cotações/pontos (ticks). Todas as referências são de
arquivos e linhas do repositório atual.

## 1. Diagnóstico: onde o M1 entra hoje

| # | Uso do M1 no motor | Local | Pode virar ticks? |
|---|---|---|---|
| 1 | MACD 12/26/9 sobre fechamentos M1 (`indicador_direcao`) | `ponte_macos.py:526–553` | Sim, com filtros (ver §4) |
| 2 | Entrada `MACD_ZERO` no hist da barra anterior + confirmação na atual; stop no H/L da vela | `executor.py:2074–2164`, `2006–2033` | Parcial: stop usa H/L, que tick não tem |
| 3 | Saída por cruzamento do hist (barra fechada) | `executor.py:2924–2977` | Exige confirmação; tick puro repinta |
| 4 | Filtro de direção da absorção (hist ≤ 0 bloqueia compra etc.) | `ponte_macos.py:965–975` | Sim, em modo secundário/híbrido |
| 5 | Filtro do Giro Renko (`_macd_permite`) | `giro_renko.py:358–371` | Sim, em modo secundário/híbrido |
| 6 | Tendência EMA20/60 M1, ATR14/60, VWAP, faixa 60m, M5 agregada | `ponte_macos.py:351–388` | **Não**: dependem de OHLC e amplitude; continuam em barras |
| 7 | Série MACD no frontend (fallback recalculado no JS sobre closes) | `app.js:634–656`, `746–792` | Visualização pode receber série pronta do servidor |
| 8 | Otimizador Renko (MACD sobre tijolos) e scripts de backtest | `otimizador_renko.py:192–219`; `scripts/backtest_macd*.py` | Comparar em backtest antes de produção |

Conclusão importante: **só os itens 1–5 pertencem à discussão de trocar M1 por
ticks**. Os itens 6 e os controles de risco por faixa/amplitude continuam
dependendo de barras, e o stop do `MACD_ZERO` usa máximo/mínimo da vela.

## 2. Melhorias de estrutura (motor e backend)

### E1. Módulo único de indicadores (maior ganho de arquitetura)

Hoje o mesmo MACD existe em 4 implementações com parâmetros diferentes:
`ponte_macos.py` (12/26/9 em bps, produção), `otimizador_renko.py` (12/26/9
sobre tijolos), `app.js` (12/26/9 no navegador, fallback visual) e
`scripts/backtest_macd.py` (8/17, sem sinal). Proposta:

```
core_engine/
  indicadores/
    __init__.py
    macd.py            # classe MACD: feed, atualiza(preco, ts), snapshot, serializa
    fonte_precos.py    # interface: FonteM1, FonteTicks, FonteMicroBarras
    tendencia.py       # EMA20/60, ATR, VWAP (migrar de ponte_macos)
```

- `MACD` com construtor `(fast=12, slow=26, signal=9, unidade="bps", deadzone_bps, min_amostras)`.
- API comum: `atualizar(preco, ts) -> dict` e `snapshot() -> {"macd","sinal","hist","pronto","fonte","amostras"}`.
- `ponte_macos`, `executor` e `otimizador` consomem a mesma classe; backtest
  scripts leem a mesma série histórica (remove a divergência 8/17 vs 12/26/9).
- Elimina cálculos duplicados e permite testar o indicador isoladamente.

### E2. Estado do indicador persistido e contrato de telemetria versionado

- Hoje as EMAs nascem no primeiro preço do processo; a semente vem das velas
  salvas (`semear_velas_m1`, `ponte_macos.py:279`), mas o estado corrente das
  EMAs do MACD não é salvo. Grave estado por ativo no Redis:
  `b3:indicadores:macd:{ativo}` com `{pc, pl, sc, n, ultimo_ts, lado, viradas}`
  e TTL; ao reiniciar, restaura e continua da mesma série.
- Padronizar o payload: bloco `indicadores: {macd: {...}, macd_fonte: "m1",
  macd_pronto: true, atualizado_em}`. O frontend deixa de inferir campos soltos.

### E3. Enxugar `executor.py` (~3.000 linhas)

Dividir por responsabilidade, mantendo a mesma porta de mensagens no Redis:

- `executor/orden_madre_macd.py` — estado e regras do `MACD_ZERO` (entrada, stop, saída).
- `executor/risco.py` — stop financeiro, break-even/trailing, lote, pnl em USD.
- `executor/mt5_client.py` — chamadas diretas ao MetaTrader5 com guarda de conta real.
- `executor/absorcao.py` — sinais de agressão/imbalance e score.
- Injeção de dependência: relógio e cliente MT5 ficam atrás de interface para
  testar `MACD_ZERO` sem plataforma.

### E4. Configuração central e validada

- Mover constantes de ambiente espalhadas (`executor.py:183–211`,
  `ponte_macos.py:156–164`) para `core_engine/config.py` com dataclasses,
  defaults únicos e validação (ex.: `HIST_MIN_BPS <= HIST_MAX_BPS`, períodos
  positivos, lotes ≥ mínimo do contrato).
- Expor os períodos do MACD (12/26/9) em ambiente, em vez de fixar no código,
  para comparar variações sem redeploy de código.

### E5. Fonte única de séries e testes

- Um serviço de séries (`series_service`) que mantenha: velas M1 (persistidas),
  buffer de ticks (hoje só `deque` de 150 na memória, `ponte_macos.py:97,558`)
  e micro-barras. Backtest e produção leem da mesma fonte.
- Testes: série sintética conhecida para o MACD (valores esperados), teste de
  warmup, de fail-open/fail-closed, de serialização do estado; adicionar
  `pytest-cov` com teto inicial. Hoje não há teste para `indicador_direcao`.

### E6. Operação

- Requirements separados para `core_engine` (ver achado da avaliação anterior:
  `httpx`, `tzdata`, `MetaTrader5` ausentes); Dockerfile alinhado ao Python 3.12
  e usuário não-root; `restart: unless-stopped` no compose; rotação de logs.
- Eventos estruturados de MACD: `MACD_ENTRADA`, `MACDSAIDA`, `BLOQ_MACD_*` com
  hist, lado, fonte e `pronto`, publicados em um stream dedicado do Redis para
  estatísticas de vitória por filtro.

## 3. Melhorias de visualização (frontend)

### V1. Painel MACD como subgráfico real

Hoje o MACD é desenhado em `<canvas>` 2D alinhado manualmente ao eixo X do
gráfico principal (`app.js:796–954`), o que exige código próprio de clip,
escala e coordenadas. Migrar para um segundo painel do `lightweight-charts`
com `HistogramSeries` (histograma) e `LineSeries` (MACD/sinal):

- Crosshair, zoom e escala nativos sincronizados com o preço.
- Menos código de alinhamento e menor risco de descompasso em Renko.
- Faixas de janela (compra/venda) como retângulos de fundo no próprio pane.

### V2. Marcação operacional no indicador

- Cruzamentos da linha zero marcados com setas; entrada e saída de posições
  `MACD_ZERO` desenhadas no MACD e refletidas no gráfico de preço, com tooltip
  contendo `hist`, lado, stop e motivo (`macd_zero`, `stop`, `stop_financeiro`).
- Linha de força (min/max bps) como faixa transparente, para visualizar
  `EXECUTOR_MACD_HIST_MIN_BPS/MAX_BPS`.

### V3. Controles e legenda

- Seletor de **fonte do indicador**: M1 / ticks / micro (reflete o motor em E2).
- Toggle por série: histograma, linha MACD, sinal, janela; botão LINHAS já existe
  (`app.js:715–729`) — ampliar para as três séries.
- Legenda viva com valores e cores atuais; badge com o número de barras de
  confirmação do preset (`curta=1`, `longa=5`) e estado `PRONTO/ESQUENTANDO`.
- Comparador: dois painéis lado a lado (M1 vs tick) durante a migração §4.

### V4. Histórico vindo do servidor

- Hoje o histórico MACD fica em `localStorage` (`app.js:406–436`), limitado ao
  navegador e perdido entre máquinas. O backend deve expor as últimas N amostras
  de cada ativo; o navegador apenas cache de sessão.
- Botão de exportar CSV/JSON da série e da lista de cruzamentos; indicador de
  frescor (idade da última amostra) e estado `sem dados` explícito.

### V5. Desempenho e qualidade do código

- Memoizar `macdLinhaEHistograma` por assinatura `(velas.length, último close,
  brick)`; hoje recalcula em cada renderização.
- `ResizeObserver` + DPR nos canvases; tratar erro de `timeToCoordinate` sem
  interromper o desenho.
- Escapar os valores de texto vindos do Redis antes de usar `innerHTML`
  (achado B6 da avaliação); substituir o Tailwind Play CDN por CSS estático.
- Remover recomputação de fallback local quando a série do servidor estiver
  disponível (duas fontes de verdade hoje: `app.js:781–791`).

### V6. Ajuda embutida

Painel "Sobre o indicador" com a fórmula em bps, períodos, fonte vigente e
significado das janelas; útil para validar mudanças como a do §4 sem perder a
rastro de decisão.

## 4. MACD em pontos/ticks no motor — avaliação

"Usar o ponto ao invés do M1" significa alimentar o EMA com a cotação
corrente (`last`/mid de bid-ask) a cada atualização, em vez do fechamento de
cada vela de 1 minuto.

### 4.1 Três alternativas

| Critério | A. Tick EMA contínua | B. Microbarras (N ticks ou Y bps) | C. Híbrido (recomendado) |
|---|---|---|---|
| Latência de sinal | Muito baixa (segundos) | Baixa (segundos/minutos) | Tick = alerta; M1 = decisão |
| Ruído / whipsaw | Alto: repica a cada bid-ask | Médio: fechamento da microbarra confirma | Baixo na decisão |
| Repaint intraperíodo | Sim, muda a cada tick | Não, se barra fechada | Não na decisão |
| Comparabilidade entre ativos | Ruim: densidade de ticks varia (BTC 24h vs WIN em pregão) | Média: parâmetro em bps ajuda | Boa: M1 padronizado |
| Stop por H/L (MACD_ZERO) | Impossível sem vela | Usa H/L da microbarra | Mantém H/L da M1 |
| Volume/agressão no EMA | Ausente | Pode somar ticks por barra | Usa agressão nos filtros atuais |
| Risco operacional | Alto sem filtros | Médio | Baixo |
| Esforço | Baixo, mas perigoso | Médio | Médio; entrega em fases |

### 4.2 Por que a troca direta (A) é arriscada hoje

1. **Sem confirmação de fechamento**: o `EXECUTOR_MACD_SAIDA_BARRA_FECHADA`
   existe justamente para evitar whipsaw de tick (`executor.py:208–211`). O tick
   remove essa proteção.
2. **Spread e repique**: usar `last` mistura bid e ask; deve-se usar mid
   `(bid+ask)/2` (`ponte_macos.py:811–813` já calcula) e aplicar deadzone em bps.
3. **Período vira contagem de ticks**: EMA12 "rápida" em ticks não equivale a
   12 minutos; em horários de alta frequência o indicador vira ruído, em pregão
   morno congela.
4. **Sem amplitude para stop**: o stop de segurança do `MACD_ZERO` usa `h/l` da
   vela (`executor.py:2024–2031`); tick não provê máximo/mínimo.
5. **Estado e aquecimento**: semear EMAs é crítico; ticks esparsos exigem
   `max_age` da amostra, senão um preço velho gera sinal "atual".
6. **Fail-open dos filtros**: `giro_renko._macd_permite` libera quando o campo
   falta; em modo tick, uma série não pronta poderia operar — deve virar
   fail-closed até `pronto=true`.

### 4.3 Desenho técnico do modo tick (para o híbrido C)

Estrutura da classe (compatível com E1):

```python
class MACDTick(MACD):
    def atualizar(self, mid: float, ts: float, bid: float, ask: float) -> None:
        # 1) ignora se |variação| < deadzone_bps (anti-spread)
        # 2) ignora se ts - ultimo_ts > max_age_s (queda de feed)
        # 3) atualiza pc/pl/sc como hoje; hist = macd - sinal
        # 4) lado só é válido com hist_min_bps e k amostras consecutivas
        # 5) snapshort: pronto=False enquanto amostras < min_amostras
```

Regras mínimas de aceite:

- Entrada de preço: mid de bid/ask; filtrar variação menor que
  `MCD_TICK_DEADZONE_BPS` (ex.: 0,1 bps) e exigir `min_amostras` (ex.: 150).
- Persistência de sinal: lado confirmado por `k` amostras consecutivas no mesmo
  sinal (equivalente à barra fechada) e `MCD_TICK_HIST_MIN_BPS`.
- Saída/histerese: virada exige persistência de `m` amostras; sem isso o badge
  muda, mas nenhuma ordem sai.
- Validade temporal: se `ts - ultimo_ts > MCD_TICK_MAX_AGE_S`, `pronto=False` e
  os filtros caem de volta para a série M1 (fallback seguro).
- Estado persistido no Redis (E2); histórico curto (ex.: 500 amostras) para o
  gráfico do painel comparador (V3).

### 4.4 O que mudaria no código

| Arquivo | Mudança |
|---|---|
| `core_engine/indicadores/macd.py` | Nova classe; interface única |
| `core_engine/indicadores/fonte_precos.py` | `FonteTicks` sobre a `deque` existente + buffer persistido |
| `ponte_macos.py:526–553` | Consumir a classe; publicar `indicadores.fonte/pronto` |
| `ponte_macos.py:965–975` | Filtro de absorção lê tick só se `pronto`; senão M1 |
| `giro_renko.py:358–371` | Fail-open passa a fail-closed quando série não pronta |
| `executor.py:2074–2164` | `MACD_ZERO` permanece em M1; opcionalmente ler tick como **pré-alerta** de tendência |
| `executor.py:2924–2977` | Saída por cruzamento continua em M1 fechada |
| `app.js` | Seletor de fonte; painel comparador; série vinda do backend |
| `scripts/backtest_macd_janelas.py` | Adaptar para reproduzir microbarras/ticks da série salva antes do uso real |

### 4.5 Migração por fases (recomendada)

- **F0 — Paralelo sombra**: calcular MACD em ticks ao lado do M1, sem enviar
  ordem; gravar cruzamentos e comparar com o M1. Métricas: número de
  cruzamentos falsos por hora, latência mediana, correlação com o hist M1.
- **F1 — Pré-alerta visual**: tick alimenta badge/janela do painel; decisão
  continua M1.
- **F2 — Filtros secundários**: Giro e absorção usam tick quando `pronto`, com
  fallback M1; medir bloqueios e PnL por fonte.
- **F3 — Decisão principal (só depois de validação)**: `MACD_ZERO` poderá usar
  microbarras (alternativa B) como fonte de entrada, mantendo stop por H/L e
  saída com confirmação; nunca tick puro (alternativa A) para fechamento de
  posição, por causa do repaint.

Critérios de aceite antes do F3: cruzamentos falsos reduzidos vs M1 no backtest,
série `pronto` em ≥ 95% do horário operacional, e resultado de papel/sombra com
drawdown não superior ao modo M1.

## 5. Priorização resumida

**P0 (estrutura e segurança da decisão)**
1. E1 + E2: módulo de MACD com estado persistido e payload versionado.
2. E4: centralizar e validar os parâmetros; E5: testes do indicador.
3. F0 do §4.5: cálculo tick em sombra, sem ordens.

**P1 (visualização e manutenibilidade)**
4. V1: pane MACD nativo no gráfico; V2: marcação de cruzamentos e operações.
5. E3: dividir `executor.py`; E6: requirements, Docker e eventos de telemetria.
6. V4: histórico MACD vindo do servidor; V5: memoização e limpeza do frontend.

**P2 (expansão)**
7. F1–F2 do §4.5; V3: comparador de fontes e controles de períodos.
8. F3 somente após validação; unificar backtest com a fonte de produção.

## 6. Recomendação direta sobre "trocar o M1 pelo ponto"

Não substituir a decisão principal por ticks puros. A arquitetura atual usa a
barra fechada justamente para confirmar viradas e proteger o stop; o tick puro
destroi essas duas propriedades. O melhor caminho é o **híbrido**: ticks para
reação visual e filtros rápidos, M1 (ou microbarras fechadas) para entrar e
sair posição, com fallback e validação em sombra antes de qualquer uso em
ordem real.
