# Handoff — Auditoria das Parciais e seu PnL (25/12/2026)

> **Objetivo da nova conversa:** Auditar ponta a ponta como as **parciais**, **breakeven**, **trailing stop** e o **PnL** (real no MT5, unificado no Giro+Manual, simulado no executor e simulado no `coletor_laboratorio.py`) são calculados, exibidos no gráfico e contabilizados.  
> **Pasta do projeto:** `C:\Users\Lucas\.config\freebuff-desktop\local-projects\136541f9-fcc1-4b51-854b-a41c700ff39f`  
> **Regra de ouro:** **DEMO apenas** (Tickmill `25408677` na porta `8000` / Redis DB `0`, XP `50534540` na porta `8001` / Redis DB `1`). Nunca operar conta real e nunca expor/commitar `.env` ou `.env.b3`.

---

## 1. Sintomas e pontos levantados para auditar

1. **Divergência observada em `TP MAN` / `PARCIAL PM`:**
   - Em `XAUUSD` (25/12), havia `2` posições `GIRO` (`VENDA`) e `21` posições `MANUAL` (`VENDA`) abertas simultaneamente, todas exibindo `alvo = 3633.83` (acima do preço de entrada `3630.48` e abaixo do preço atual `3637.67` no momento da inspeção).
   - **Auditar:**
     - Como `core_engine/executor.py` (`_atualizar_tp_giro_mt5_sync`) e `core_engine/giro_renko.py` definem e atualizam o `TP` quando existem posições `GIRO` + `MANUAL` no mesmo lado.
     - Se `_tickets_sltp_manual` protege de fato contra sobrescrita quando o operador ajusta `SL`/`TP` no gráfico.
     - Por que em `VENDA` com `GIRO+MANUAL` o TP pode acabar acima da entrada (lucro negativo ou ajuste de PM) e como o painel deve exibir isso claramente.

2. **Auditoria de Parciais (regras do Laboratório vs. Executor vs. Coletor):**
   - Regras documentadas na aba **Laboratório** (`backend_api/laboratorio.py`):
     - Entrada padrão / posição máxima: **4 contratos** (`2` na 1ª parcial · `50%`, `1` na 2ª parcial + breakeven · `30%`, `1` carrega · `20%`).
     - `USTEC` / `US500`: `+5 pts` (50%), `+10 pts` (30% + BE), trailing `10 pts` acima de `+30 pts`, stop `20 pts`.
     - `WING27`: `+30 pts` (50%), `+50 pts` (30% + BE), trailing a partir de `+100 pts`.
     - `WDOF27`: `+3 pts` (50%), `+5 pts` (30% + BE), trailing a partir de `+6 pts`.
   - **Auditar:**
     - Comparar o PnL ponderado calculado em `scripts/coletor_laboratorio.py` (`pnl_regras_pts` com pesos `0.50 / 0.30 / 0.20`) contra o PnL real de `dados/laboratorio.csv` (`pnl_real_pts`) e contra a lógica real do `core_engine/executor.py` e `core_engine/giro_renko.py`.
     - Verificar conversão pontos ↔ financeiro (`US$` / `R$`) por ativo (Forex, Ouro `XAUUSD`, Índices `USTEC`/`US500`, `BTCUSD`, `WING27`, `WDOF27`) tanto no backend quanto no painel (`frontend_web/app.js` e `frontend_web/estudos_chart.js`).

3. **Auditoria de Comportamento Visual e Arraste das Ordens:**
   - Em `frontend_web/app.js` (`montarDescricoesOrdensAtivo`):
     - `MAN` foi ajustada para linha sempre sólida (`LS.Solid`).
     - Quando `temGiroMesmoLado` é verdadeiro, `MAN` continua ocultando seu `STOP`/`TP` próprio e somando no `GIRO+MAN` (`PARCIAL PM`). Auditar se o PnL exibido na etiqueta `MAN` vs `GIRO+MAN` está somando `lucro_usd + swap_usd` sem dupla contagem nos resumos.
     - Auditar `PARC C` vs `PARC V` quando há Compra e Venda abertas simultaneamente (ex.: `BTCUSD`).

---

## 2. Estado atual do projeto (25/12/2026)

- **Aba Laboratório (v1 + Passo 2):**
  - `backend_api/laboratorio.py` + `GET /api/laboratorio` em `backend_api/main.py`.
  - 17 ativos configurados com posição máxima (`4 contratos`), parciais, medição inicial do Kaggle (`MNQ`, `NQ`, `USTEC`) e leitura ao vivo do Redis (`b3:estado:telemetria`, `b3:historico:velas1m:<ATIVO>`, `b3:config:renko`), calculando bricks Renko, convergência de alta/baixa (%) e sugestão de trailing do `USTEC`.
- **Coletor do Laboratório:**
  - `scripts/coletor_laboratorio.py` varre `dados/caminhos/*.json` e `dados/caminhos_b3/*.json` (incremental, leitura `utf-8-sig`, `MIN_PONTOS = 10`) e alimenta `dados/laboratorio.csv` (`2.676` operações registradas).
- **Gráfico e Ordens:**
  - Arraste de ordens (`ENTRADA`, `SL`, `TP`, `PENDENTE`) em `frontend_web/estudos_chart.js` e `frontend_web/app.js` (envio paralelo em múltiplas pernas, snap de precisão/tick, sem `setPointerCapture` travando `pointerup`).
  - Linha vertical do cursor (`crosshair`) espelhada na janela do indicador MACD (`desenharSobreposicaoMacd`).

---

## 3. Arquivos principais para abrir na auditoria

- `core_engine/executor.py` (lógica de parciais, BE, trailing, `_atualizar_tp_giro_mt5_sync`, `_modificar_sltp_ticket_mt5_sync`, contabilidade de PnL)
- `core_engine/giro_renko.py` (cálculo de PM e TP PM)
- `scripts/coletor_laboratorio.py` + `dados/laboratorio.csv`
- `backend_api/laboratorio.py`
- `frontend_web/app.js` (`montarDescricoesOrdensAtivo`, `calcularPnlSimuladoAbertoAtivo`, `executarAlterarOrdemGrafico`)
- `frontend_web/estudos_chart.js` (`estimarFinanceiro`, `desenharPreviaArrasteOrdem`, `instalarArrasteOrdens`)
