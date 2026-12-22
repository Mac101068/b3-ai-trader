# Documentação do indicador MACD — B3 AI Trader

Objetivo: descrever o que o indicador MACD é neste projeto, como é calculado,
onde é usado, quais parâmetros o regulam e como aparece no painel.

## 1. Resumo em uma linha

É um **MACD clássico 12/26/9 sobre fechamentos M1**, medido em **bps relativos**,
usado de três formas: (a) filtro de direção dos sinais de absorção e do Giro Renko,
(b) estratégia própria "ordem mãe MACD_ZERO" com entrada no viés do histograma e
saída no cruzamento para o lado oposto, e (c) indicador visual nos dois painéis
dedicados do frontend (Direção e Alternativo).

## 2. Cálculo (fonte canônica: `core_engine/ponte_macos.py`)

Função `indicador_direcao(ativo, janela)` — linhas 526–553.

- Série: fechamentos das velas M1 do ativo (`self._velas_m1[ativo]`), já fornecidas
  pelo EA via telemetria. Não usa fluxo de agressão/volume no cálculo.
- Médias exponenciais contínuas, alpha = 2 / (período + 1):
  - EMA rápida: `pc = px · (2/13) + pc · (1 − 2/13)` (período 12)
  - EMA lenta: `pl = px · (2/27) + pl · (1 − 2/27)` (período 26)
  - Linha MACD em bps: `macd_bps = (pc − pl) / px × 10000`
  - Linha de sinal: EMA9 do `macd_bps`, alpha = 2/10
  - Histograma: `hist = macd_bps − sinal`
- Sem EMA pré-aquecimento explícito: a primeira amostra semeia `pc = pl = px`;
  os resultados só ganham consistência após algumas dezenas de barras.
- Significado dos sinais publicados no Redis (payload por ativo, linhas 1144–1146):

| Campo no payload | Conteúdo |
|---|---|
| `macd` | Linha MACD (EMA12 − EMA26), bps |
| `macd_sinal` | Linha de sinal (EMA9 do MACD), bps |
| `direcao_macd` | Histograma `macd − sinal`; **>0 = comprador, <0 = vendedor** |

Ponto importante: a unidade é **bps relativo ao preço** (`diferença / preço × 10⁴`),
não pontos absolutos. Isso deixa a escala comparável entre ativos muito diferentes
(WIN/WDO/USD/BTCUSD), mas não é o MACD de preço absoluto de plataformas comuns.

## 3. Usos no motor

### 3.1 Filtro do sinal de absorção (`ponte_macos.py:965–975`)

- Ligado por `PONTE_MACD_BLOQUEAR_CONTRARIO=1` (padrão ligado).
- `PONTE_MACD_BLOQUEAR_ATIVOS=` vazio = aplica em todos os ativos; lista separada
  por vírgula restringe a um conjunto.
- Regra: bloqueia COMPRA quando `hist ≤ 0`; bloqueia VENDA quando `hist ≥ 0`.
  Em outras palavras, só entra comprado com histograma positivo e vendido com
  histograma negativo.

### 3.2 Filtro do Giro Renko Hedge (`giro_renko.py:358–371`, `_macd_permite`)

- COMPRA permitida somente se `direcao_macd > 0`; VENDA somente se `< 0`.
- Fail-open: campo ausente ou não numérico libera o sinal (decisão consciente
  para não travar o scalper se a telemetria MACD cair).
- Cada bloqueio é contabilizado em `stats["bloqueios_macd"]` e registrado como
  evento `BLOQ_MACD_COMPRA/VENDA` no estado do ativo.

### 3.3 Estratégia própria — ordem mãe `MACD_ZERO` (`executor.py:2074–2164`)

Esta é a estratégia que realmente abre posições próprias usando o MACD.

**Ativos e lote**

- `EXECUTOR_MACD_ZERO_ATIVOS=BTCUSD` (lista separada por vírgula; vazio desliga).
- `EXECUTOR_MACD_ZERO_LOTE=0.5`: lote MT5 fixo, independente do Giro e do limite
  de contratos da estratégia de absorção.

**Regra de entrada** (muda a cada minuto M1 fechado)

1. Usa o histograma da **barra M1 anterior** (`hist_anterior`) para definir o lado:
   `>0 → COMPRA`, `<0 → VENDA`, `=0 → fora`.
2. Exige confirmação na barra atual: COMPRA só se `hist_atual > 0`; VENDA só se
   `hist_atual < 0` (linhas 2134–2137).
3. Filtros de força do histograma (medidos nos dois valores):
   - `EXECUTOR_MACD_HIST_MIN_BPS=0.5`: ignora hists fracos (< 0,5 bps).
   - `EXECUTOR_MACD_HIST_MAX_BPS=0.0`: teto desligado por padrão; se > 0, ignora
     hists muito esticados (evita comprar no topo de extensão).
4. Rejeita se: ativo já com posição aberta/pausada, `pode_operar` falso, ou
   bloqueio manual do lado ativo.
5. `EXECUTOR_MACD_BLOQUEIO_MANUAL_S=300`: após fechamento manual, o mesmo lado
   fica impedido por 300 s.

**Ordem e stop de segurança** (`_abrir_macd_zero`, `_stop_macd_zero`, 2006–2072)

- Ordem a mercado, **sem alvo/travamento de lucro** (`sem_alvo=True`).
- Stop de segurança: `EXECUTOR_MACD_STOP_TICKS=2` blocos Renko (ou `point` se não
  houver bloco customizado) para além da mínima (COMPRA) / máxima (VENDA) do
  candle-sinal.

**Regras de saída** (`_avaliar_posicoes`, 2833–2977; precedência nesta ordem)

1. Stop financeiro em USD (`stop_financeiro_usd` do painel).
2. Alvo atingido (não aplica neste tipo, que é sem alvo) ou stop de preço atingido.
3. **Cruzamento do histograma para o lado contrário** (`EXECUTOR_MACD_STOP_ZERO=1`,
   padrão ligado): COMPRA fecha quando o hist fica < 0; VENDA fecha quando > 0.
   Motivo de saída registrado: `macd_zero`.
4. `EXECUTOR_MACD_SAIDA_BARRA_FECHADA=1` (padrão ligado): a saída usa o histograma
   da barra M1 **fechada**, não o valor do tick corrente, para evitar whipsaw.
5. Break-even/trailing ficam **desligados** para posições `MACD_ZERO`
   (`executor.py:3264`): a gestão é stop de segurança + cruzamento do histograma.

### 3.4 Otimizador Renko (`backend_api/otimizador_renko.py:47–49, 192–219`)

- Mesma família 12/26/9, mas calculada sobre o **fechamento dos tijolos Renko**
  construídos a partir dos ticks coletados (não sobre velas M1).
- Cada candidato de tijolo (1,5 … 24 bps) gera trades na cruzada do histograma
  pela linha zero; o backend ranqueia por PnL em bps e cacheia por 6 h.
- É uma ferramenta de pesquisa/backtest, não executa ordens.

### 3.5 Scripts de pesquisa (`scripts/`)

| Script | Hipótese testada | Observação |
|---|---|---|
| `backtest_macd.py` | Bloqueio do sinal contra um MACD simples (EMA8 − EMA17, bps) sobre trades WING27 históricos | Parâmetros diferentes do indicador de produção; aproximação |
| `backtest_macd_filtro.py` | Filtro estrito (hist contrário bloqueia) vs relaxado, 12/26/9 | Sem custos; aproximação |
| `backtest_macd_janelas.py` | Janela CURTA (venda confirma em 1 barra negativa) vs LONGA (5 barras) sobre M1 lidas do Redis | Igual lógica de janelas do frontend |

## 4. Painel frontend (`frontend_web/app.js`)

### 4.1 Dados recebidos e armazenados

- Cada amostra de telemetria alimenta as séries do ativo:
  `serie.macd` ← `direcao_macd` (histograma), `serie.macdLinha` ← `macd`,
  `serie.macdSinal` ← `macd_sinal`, `serie.macdTempos` ← timestamp (493–497).
- Persistência local no `localStorage` sob `b3_macd_hist_v2_<ATIVO>`, com teto de
  histórico `HIST_MAX`; recarregada no início (406–436).

### 4.2 Painel "Direção" (`desenharMacdGrafico`, 796–954)

- Histograma em barras verdes (`#00c805`) quando ≥ 0 e vermelhas (`#ff3b30`)
  quando < 0; linha zero cinza; grades e rótulos ±maxAbs no eixo direito.
- Linha MACD em azul (`#38bdf8`, espessura 1,4) e linha de sinal em amarelo
  (`#fbbf24`, espessura 1,0); ligáveis pelo botão **LINHAS ON/OFF**, preferência
  salva em `b3_macd_linhas_v1` (715–729).
- Valor numérico do último histograma em `#macd-valor` (e `#macd-valor2` no
  painel alternativo), formatado com 4 casas e sinal ± (577–581, 2038–2042).
- Faixas de fundo verde/vermelha indicam a janela de operação vigente.

### 4.3 Janela de operação calculada no cliente (`calcularJanelasMacd`, 666–690)

Diferente dos filtros do motor, aqui a janela é derivada da **linha MACD**
(não do histograma):

- Janela **COMPRA** abre assim que a linha MACD fica ≥ 0.
- Janela **VENDA** só abre depois de N barras seguidas com linha < 0; um dip do
  histograma com a linha ainda positiva **não** abre venda.
- Presets: **CURTA** (`confirmaVenda=1`) e **LONGA** (`confirmaVenda=5`; padrão);
  preferência em `b3_macd_alt_preset_v1` (706–714, 730–745).
- Badge `JANELA COMPRA / JANELA VENDA` no cabeçalho (691–705).

### 4.4 Painel alternativo (`desenharMacdAlternativo`, 956–1012)

Mesma janela, mas barras **espelhadas**: na janela de COMPRA todas sobem (hists
negativos refletidos para cima); na VENDA todas descem. Usa a mesma escala
compartilhada do painel principal para comparação direta.

### 4.5 Alinhamento com o gráfico de preço (`seriesMacdAlinhadas`, 746–792)

- No gráfico **Renko**, usa o MACD das velas M1 fechadas e distribui o último valor
  conhecido sobre as coordenadas X dos tijolos (mesma fonte do filtro do motor).
- Nos demais tipos de gráfico, recalcula localmente `macdLinhaEHistograma(closes)`
  a partir dos fechamentos das barras exibidas (fallback aproximado quando a série
  do servidor ainda é curta).
- Desenhos manuais do `estudos_chart.js` (linhas, retas, canais, retângulos,
  vlines/hlines) também são sobrepostos nesta janela MACD (`:1592+`).

### 4.6 Painel “Tick · sombra (F0)”

Terceiro painel do card MACD, alimentado por `macd_tick` e `macd_comparacao`
publicados pela ponte (modo sombra, ver §7). É **somente observação**: nenhuma
ordem usa essa série.

- Canvas `#macd-tick-canvas` com altura própria (`--macd-altura-tick`, base 110 px,
  arrastável pela alça `data-ind-resize="tick"`).
- Barras posicionadas pelo timestamp real de cada amostra (não pelo eixo das
  velas), com linha zero, grade e rótulos ±máximo da janela visível.
- Cor cheia quando o calculador está `pronto`; cor esmaecida (alpha 0,3)
  enquanto “esquentando” — sinal visual de que não se deve confiar ainda.
- Linhas MACD (azul) e sinal (amarela) seguem o botão **LINHAS ON/OFF** do painel
  Direção.
- Cabeçalho: badge `PRONTO n` / `ESQUENTANDO n` / `SEM DADOS`, valor do hist em
  `#macd-tick-valor` e comparador `M1 ▲ · TICK ▲ · OK | DIVERGE`.
- O badge e o valor refletem **sempre a última amostra** da série, inclusive quando
  o desenho sai cedo (`aguardando ticks` / `fora da janela visível`). O estado de
  prontidão vem de `macd_tick.pronto`, não de heurística local.
- Botão **TICK: ON/OFF** (`b3_macd_tick_v1` no `localStorage`) oculta apenas o
  canvas e a alça; o cabeçalho permanece para leitura dos badges.
- Série em memória limitada a `MACD_TICK_MAX = 600` amostras; **não** é salva no
  `localStorage` (é efêmera e muda a cada sessão).

## 5. Parâmetros e defaults (`.env.example`)

Chaves do motor (`executor.py:183–211` e `ponte_macos.py:156–164`):

| Variável | Default | Efeito |
|---|---|---|
| `EXECUTOR_MACD_ZERO_ATIVOS` | `BTCUSD` | Ativos da ordem mãe MACD_ZERO; vazio desliga |
| `EXECUTOR_MACD_ZERO_LOTE` | `0.5` | Lote MT5 fixo da ordem mãe |
| `EXECUTOR_MACD_STOP_ZERO` | `1` | Liga a saída por cruzamento do histograma |
| `EXECUTOR_MACD_STOP_TICKS` | `2` | Distância do stop de segurança em blocos/ticks fora do candle-sinal |
| `EXECUTOR_MACD_HIST_MIN_BPS` | `0.5` | Histograma mínimo (bps) nos dois lados da confirmação |
| `EXECUTOR_MACD_HIST_MAX_BPS` | `0.0` | Teto de histograma; 0 = desligado |
| `EXECUTOR_MACD_SAIDA_BARRA_FECHADA` | `1` | Saída usa M1 fechada (não tick) |
| `EXECUTOR_MACD_BLOQUEIO_MANUAL_S` | `300` | Bloqueio de reentrada no mesmo lado após fechar manual |
| `PONTE_MACD_BLOQUEAR_CONTRARIO` | `1` | Filtro de direção na absorção |
| `PONTE_MACD_BLOQUEAR_ATIVOS` | vazio (todos) | Restringe o filtro a uma lista |
| `PONTE_MACD_SHADOW_TICKS` | `1` | Liga o MACD sombra por tick (F0) na ponte |
| `PONTE_MACD_SHADOW_DEADZONE_BPS` | `0.1` | Variação mínima de preço para atualizar no modo tick |
| `PONTE_MACD_SHADOW_MIN_AMOSTRAS` | `60` | Amostras até o sombra ficar `pronto` |
| `PONTE_MACD_SHADOW_MAX_AGE_S` | `15.0` | Idade máxima da amostra antes de considerar inválida |
| `PONTE_MACD_SHADOW_TTL_S` | `900` | TTL do estado/snapshot do sombra no Redis |
| `PONTE_MACD_SHADOW_SALVO_S` | `5.0` | Intervalo mínimo entre gravações no Redis |

Parâmetros fixos do cálculo: 12 / 26 / 9; não são expostos em variáveis de ambiente.

## 6. Observações de engenharia

1. **Três implementações do MACD no ecossistema**: ponte (M1, produção), frontend
   (closes do timeframe visível, fallback visual) e otimizador (tijolos Renko). A
   fonte canônica para decisão de trade é a ponte; o frontend só desenha.
2. **Scripts de pesquisa usam parâmetros próprios** (ex. EMA8/17 no
   `backtest_macd.py`) e não devem ser confundidos com o indicador de produção.
3. **Fail-open nos filtros secundários**: Giro libera se `direcao_macd` faltar;
   a estratégia MACD_ZERO só entra com hist presente e `pode_operar=true`.
4. **Sem gestão de alvo no MACD_ZERO**: lucro não é buscado por TP; a tese é
   acompanhar o viés do histograma até a reversão, protegido pelo stop do candle.
5. **Cálculo agora tem módulo e testes próprios**: `core_engine/indicadores/macd.py`
   (`MACDCalculator` + `macd_fechamentos`) é coberto por
   `tests/test_indicador_macd.py`. A ponte ainda usa `indicador_direcao` para a
   decisão M1, mas o modo sombra já consome a classe nova.

## 7. Modo sombra por tick (F0)

Implementado em `ponte_macos.py` (`_macd_shadow_calculadora`,
`_macd_shadow_alimentar`, `:279+` e bloco após `direcao_macd` no payload).

- Preço de entrada: **mid de bid/ask** (`(bid+ask)/2`), com fallback para `last`
  quando o book não vem.
- Stateful por ativo, com deadzone (`0,1 bps`), amostras mínimas (60) e
  `max_age_s` (15 s); `pronto` só é `true` depois do warmup.
- Publica no payload: `macd_tick = {macd, sinal, hist, pronto, valido, amostras,
  lado, viradas, ultimo_ts}` e `macd_comparacao = {lado_m1, lado_tick, concorda}`.
- Persiste estado e snapshot no Redis (`b3:indicadores:macd:shadow:state` e
  `b3:indicadores:macd:shadow`), com TTL de 15 min e gravação a cada 5 s, para
  sobreviver a reinícios da ponte.
- **Não alimenta ordens**: filtros de absorção, Giro Renko e MACD_ZERO continuam
  lendo o histograma M1. O painel do §4.6 é o único consumidor hoje.

Métrica a observar antes de promover para F2: taxa de `concorda=false`, número de
`viradas` por hora e latência entre virada do tick e virada do M1.
