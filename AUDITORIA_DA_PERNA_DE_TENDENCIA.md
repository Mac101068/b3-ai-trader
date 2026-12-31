# Auditoria da Perna de Tendência & Consolidação (31/12/2026)

> **Data de consolidação:** 31/12/2026 · ~15:10 BRT  
> **Projeto:** B3 AI Trader (`https://github.com/Mac101068/b3-ai-trader.git` · branch `main`)  
> **Escopo:** Avaliação pós-equilíbrio de lotes, calibração individual do Giro, automação do Laboratório, melhorias visuais no painel, trava diária B3 às 18:00 BRT e **Filtro de Tendência por Pernas Maiores (ZigZag)**.

---

## 1. Linha do Tempo e Evolução dos Dados (31/12/2026)

Comparativo entre as janelas medidas em `dados/historico_pnl_diario.json` (Tickmill DEMO `25408677`) e `dados/laboratorio.csv`:

| Marco Horário (BRT) | Total Fechados (Forex) | `MACD` (Delta Trades · WR · Realizado · Comissão) | `GIRO` (Delta Trades · WR · Realizado · Comissão) | Laboratório (`2/1/1`) |
|---|---:|---|---|---|
| **08:08 BRT** *(base)* | 840 | `7` tr · WR `71,4%` · `+US$ 9,97` · com `-US$ 4,62` | `448` tr · WR `57,8%` · `-US$ 188,48` · com `-US$ 75,36` | `3.527` linhas |
| **11:49 BRT** *(pré-ajuste MACD `0.20`)* | 1.188 | `+97` tr · WR `54,7%` · `-US$ 121,25` · com `-US$ 40,32` | `+242` tr · WR `66,9%` · `+US$ 4,85` · com `-US$ 49,50` | `65` caminhos (`08:05–12:05`): `3,1%` TS |
| **14:26 BRT** *(pós `MACD 0.50` + Giro ind.)* | 1.909 | `+127` tr · **WR `66,9%`** · `-US$ 39,53` · com `-US$ 37,92` | `+570` tr · WR `59,0%` · `-US$ 229,64` · com `-US$ 80,94` | `54` caminhos (`12:05–14:26`): **`14,8%` TS** |

### Principais Achados da Auditoria
1. **Filtro `MACD_HIST_MIN_BPS=0.50`:** elevou o Win Rate do `MACD` de `54,7%` para **`66,9%`** e zerou a perda bruta (`-US$ 1,61` antes da comissão), mas com `-US$ 37,92` de comissão em 2h37; por isso foi elevado para **`0.80`**.
2. **Comissão nos pares FX do `GIRO`:** pares FX com bricks curtos (`0.0003–0.0004`) e `STRADDLE=1` sem filtro direcional pagaram `-US$ 205,80` de comissão no dia. Foram ampliados os bricks FX (`0.0006–0.0008` e `USDJPY 0.090`) e ativado `EXECUTOR_GIRO_MACD_FILTRO=1`.
3. **Entradas contra a Perna Maior (`USTEC`):** na sessão da tarde (`12:05–14:45 BRT`), `USTEC` formou uma perna macro de baixa de ~400 pts e repiques curtos abriram compras contra a tendência principal (`9` stops em `13` entradas no laboratório).

---

## 2. Filtro de Tendência por Pernas Maiores (ZigZag)

### Arquitetura (`core_engine/tendencia_macro.py`)
- **`calcular_tendencia_perna_maior(velas, brick, reversao_bricks=8.0, preco_atual=0.0)`**:
  - Lê as velas `M1` do Redis (`b3:historico:velas1m:<ATIVO>`) + preço atual.
  - Constrói pivôs ZigZag exigindo reversão mínima de **`8 × brick`** (ex.: `USTEC`: `8 × 6,92 ≈ 55,36 pts`), ignorando micro-repiques.
  - Classifica a tendência macro em:
    - **`BAIXA`**: perna ativa de baixa com último fundo rompido ou topos descendentes (`T2 < T1`).
    - **`ALTA`**: perna ativa de alta com último topo rompido ou fundos ascendentes (`F2 > F1`).
    - **`NEUTRO`**: transição/lateralidade sem rompimento estrutural.

### Bloqueio e Zeragem Automática (`core_engine/executor.py` & `core_engine/giro_renko.py`)
- **Entradas bloqueadas contra a tendência macro:**
  - `MACD_ZERO`, `TELEMETRIA` e `GIRO` (`_abrir_perna`) não abrem `COMPRA` em `BAIXA` nem `VENDA` em `ALTA`.
- **Zeragem automática na reversão (`REVERSAO_MACRO`):**
  - No `GiroRenko._processar_hedge_b3`: se houver pernas abertas contrárias à `tendencia_macro` atual, executa `_zerar_ciclo_hedge(..., "REVERSAO_MACRO")` e emite `GIRO_ZERAR` **antes** de abrir novas pernas na nova direção.
  - No `executor._processar_giro`: se a ordem mãe (`MACD_ZERO`/`TELEMETRIA`) estiver aberta contra a nova tendência macro, encerra via `_fechar_telemetria(ativo)`.
  - **Ordens manuais (`magic = 0`)** permanecem isoladas dessa regra.
- **Variáveis (`.env`):** `EXECUTOR_FILTRO_PERNA_MAIOR=1`, `EXECUTOR_PERNA_MAIOR_BRICKS=8.0`.

---

## 3. Calibração Individual do Giro & Automação do Laboratório

### Giro por Ativo (`.env` & `backend_api/otimizador_parciais.py`)
- Adicionada `otimizar_giro_ativo()` em `backend_api/otimizador_parciais.py`, calculando `max_lado` (`1`, `2`, `3`), `espaco_bricks` (`1.0`, `1.5`, `2.0`) e `stop_emerg_usd` (`15`, `25` USD; `120`, `200` BRL na B3) por ativo.
- `aplicar_parciais_no_redis()` persiste `b3:config:giro_lab` e o `executor.py` (`_aplicar_giro_lab`) aplica em tempo real com cache de `2s`.
- Adicionado `EXECUTOR_GIRO_HEDGE_BRICK_US500=1.5` (estava sem override no `.env`) e ajustado `EXECUTOR_GIRO_STOP_EMERG_USD=25` (antes `60`).

### Auto-Calibração do Laboratório por Tempo + Medição (`backend_api/main.py`)
- Tarefa `_loop_autocal_laboratorio` no `lifespan` do FastAPI:
  - Verifica a cada `5 min` se passaram **`1800s` (30 min)** **E** entraram pelo menos **`8` novos caminhos** (`contar_caminhos_disponiveis()`).
  - Recalibra sobre uma **janela deslizante dos últimos `50` caminhos** por ativo (`janela_recente=50`), aplica no Redis e grava log em `dados/lab_autocal_log.jsonl`.
  - Endpoint de status: `GET /api/laboratorio/autocal-status`.
- **Regra de processo:** otimizações pesadas e grades amplas seguem via pipeline Kaggle (`scripts/rodar_no_kaggle.py`).

---

## 4. Trava Diária B3 às 18:00 BRT (`core_engine/executor.py` & `.env.b3`)

- Adicionada `_verificar_fechamento_b3_diario(dados_mt5)` no loop do MT5:
  - A partir das **`18:00 BRT`** (`EXECUTOR_B3_ZERAR_HORA=18:00` no `.env.b3`), encerra todas as posições automáticas, **manuais** (`_zerar_manual_ativo_mt5_sync`) e **pendentes** (`_cancelar_todas_pendentes_mt5_sync`) do perfil B3, sem acionar bloqueio permanente de pânico para o pregão seguinte.
  - `_fora_janela_b3_entrada` também bloqueia novas entradas após `EXECUTOR_B3_ZERAR_HORA`.

---

## 5. Evoluções Visuais no Painel (`frontend_web/index.html` & `app.js` · `v=20261231l`)

- **Gráfico Principal — Botão `Pernas: ON/OFF` + Badge Macro:** desenha o ZigZag (`8 × brick`) nativamente via `LineSeries` sobre o gráfico Renko, com marcadores nos pivôs e badge `Macro: ALTA (só COMPRA)` / `Macro: BAIXA (só VENDA)` / `Macro: NEUTRO`.
- **Botão `⟲ Robô` (`brickSizeRoboDoAtivo`):** corrigido para priorizar o brick efetivo ao vivo do `Giro`/Auto-Calibrador (`giroDados.ativos[sym].hedge.brick`) e do Laboratório antes de recorrer ao valor estático de `b3:config:renko`.
- **Indicador MACD (`desenharMacd`):** 4 cores de momentum, linha de contorno amarela, grade/eixo Y na direita, linhas de referência `±0,50 bps` e leitura de tendência (`↗`/`↘`).
- **Histórico de Operações (`view-operacoes`):**
  - Filtro de janela/quantidade (`#ops-janela`: `Últimos 100`, `250`, `2h`, `6h`, `Todos`) e truncamento `limit_mt5` em `GET /api/operacoes` para abertura instantânea.
  - Nova coluna **`Pontos`** ao final da tabela (verde para gain, vermelho para loss).
- **Laboratório (`app.js`):** exibe `Giros/Lado · Esp · Emerg` na linha `Calibrado Lab` de cada ativo.

---

## 6. Validações Executadas
- `py_compile`: `core_engine/tendencia_macro.py`, `core_engine/giro_renko.py`, `core_engine/executor.py`, `backend_api/otimizador_parciais.py`, `backend_api/main.py` — **aprovados**.
- `node --check frontend_web/app.js` — **`JS OK`**.
- Teste unitário de `tendencia_macro.py` no cenário `USTEC` (`27480 → 27035`, `brick=6.92`) — **`BAIXA` (`COMPRA: False | VENDA: True`)**.
- Teste unitário de `GiroRenko` na reversão `ALTA → BAIXA` — **`['GIRO_ZERAR', 'GIRO_MERCADO_VENDA|0.1|50']`**.
