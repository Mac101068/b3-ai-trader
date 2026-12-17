# Handoff — Nova Conversa: Dados de Mercado & Curva de Capital (AI Trader)

> **Data do ponto de partida:** 17/12/2026 · 08:00 BRT  
> **Pasta do projeto:** `C:\Users\Lucas\.config\freebuff-desktop\local-projects\136541f9-fcc1-4b51-854b-a41c700ff39f`  
> **Python do projeto:** `C:\Users\Lucas\AppData\Local\Programs\Python\Python312\python.exe` (NÃO usar o venv do `RoboFluxoB3`)  
> **Objetivo principal da nova conversa:** auditar os dados limpos coletados ao longo do pregão de hoje (Forex/Ouro + B3 WIN/WDO), rodar otimização na nuvem pelo Kaggle e consolidar a inversão positiva da curva de capital.

---

## 1. Segurança (Regras Obrigatórias)
- **Contas alvo 100% DEMO — nunca operar conta real:**
  - **Forex & Ouro (Tickmill):** conta DEMO `25408677` (`USD`, `HEDGING`).
  - **B3 (XP Investimentos):** conta DEMO `50534540` (`XPMT5-DEMO`, `BRL`, `HEDGING`, atualmente em **`EXECUTOR_ENVIAR_MT5=0` — modo simulado**).
- **Segredos:** `.env` e `.env.b3` estão no `.gitignore`. Nunca imprimir nem commitar tokens (`KAGGLE_API_TOKEN`) ou credenciais.
- **Git:** `origin` = `https://github.com/Mac101068/b3-ai-trader.git` (branch `main`). Nunca dar `git push` sem pedido explícito.

---

## 2. Arquitetura Atual (2 Perfis Isolados · Mesmo Código · Mesmo Redis Local)

O servidor **Redis local nativo** (`tools/redis/redis-server.exe`, `127.0.0.1:6379`, ~15 MB RAM, sem limite de requisições) é compartilhado pelos dois perfis com **bancos e canais pub/sub totalmente isolados**:

| Recurso | Perfil 1 — Forex & Ouro | Perfil 2 — B3 (`WING27` / `WDOF27`) |
|---|---|---|
| **Painel Web** | `http://localhost:8000/forex` | `http://localhost:8001/b3` |
| **Arquivo de ambiente** | `.env` | `.env.b3` |
| **Redis DB / Canais** | `db=0` · `b3:canal:*` | `db=1` · `b3xp:canal:*` |
| **Terminal MT5** | `C:\Program Files\Tickmill MT5 Terminal\terminal64.exe` | `C:\Program Files\MetaTrader 5 Terminal\terminal64.exe` |
| **Pasta MQL5\Files** | `...\29E91DA909EB4475AB204481D1C2CE7D\MQL5\Files` | `...\FB9A56D617EDDDFE29EE54EBEFFE96C1\MQL5\Files` |
| **Execução** | DEMO ativa (`EXECUTOR_ENVIAR_MT5=1`) | **SIMULADO** (`EXECUTOR_ENVIAR_MT5=0`) |
| **Estratégia ativa** | Absorção `reversao` + filtro `EMA20/EMA60` M1 | **Giro Hedge Renko B3** (`EXECUTOR_GIRO_MODO=hedge_b3`) + Book DOM real |
| **Ativos ativos** | `XAUUSD`, `USDJPY`, `AUDUSD`, `AUDCAD`, `GBPUSD`, `USDCAD`, `USDCHF` (`USDBRL`/`HK50` bloqueados) | `WING27` (contrato vigente) e `WDOF27` |
| **Caminhos gravados** | `dados/caminhos/` | `dados/caminhos_b3/` |
| **Scripts / Atalhos** | `scripts/iniciar_app.ps1` · `scripts/parar_app.ps1` | `scripts/iniciar_b3.ps1` · `scripts/parar_b3.ps1` |

---

## 3. Calibrações Recentes (para comparar "antes vs depois" das 06:53 BRT)

### Forex & Ouro (`:8000`)
- **Bugs corrigidos às 06:53 BRT:**
  1. Reentrada em `6–10 ms` após Stop Loss corrigida em `core_engine/executor.py`: agora toda saída reseta cooldown (`180s`), dobra para **`360s` após stop** (`EXECUTOR_COOLDOWN_POS_STOP_MULT=2.0`) e **bloqueia o mesmo lado perdedor por `900s`** (15 min).
  2. Limite real **`max_posicoes_abertas = 3`** respeitado no executor (antes abria 7 pares USD juntos).
  3. Filtro de tendência real **`EMA20/EMA60` em M1** (`core_engine/ponte_macos.py`, semeado do Redis) bloqueando entradas contra tendência clara de 1h.
  4. Gatilhos de absorção endurecidos (`PONTE_LIMIAR_VOLUME_AGREDIDO=1.30`, `PONTE_LIMIAR_AGRESSAO_SEM_BOOK=0.25`, `PONTE_LIMIAR_AMPLITUDE_BPS=10.0`).
  5. Stops/alvos calibrados: **Forex `15 / 30 bps`** (`0.15% / 0.30%`, lote `0.1`), **Ouro `XAUUSD` `25 / 50 bps`** (`0.25% / 0.50%`, lote `0.01`), timeout `3600s`, trailing `70%/40%`, filtro de spread `≤ 25%` do stop.
- **Ponto a checar na auditoria:** confirmar se a aba duplicada de `USDCHF` (perfil `British Pound` do MT5 Tickmill) foi fechada pelo usuário.

### B3 — Giro Hedge Renko (`:8001` · `core_engine/giro_renko.py`)
- **`WING27`:** bloco Renko `50 pts`, alvo `+50 pts` (`R$ 10,00`/contrato), sem stop, tolerância de zeragem `≤ 5 pts` (`R$ 1,00`).
- **`WDOF27`:** bloco Renko `2 pts`, alvo `+2 pts` (`R$ 20,00`/contrato), sem stop, tolerância de zeragem `≤ 0,5 pt` (`R$ 5,00`).
- **Mecânica:** fechou bloco positivo → compra (+gain) e agenda limite de venda no fechamento do próximo bloco negativo (e vice-versa). Mantém `max_por_lado = 1` (hedgeado 1×1); quando o `realizado_ciclo + flutuante >= -tolerância`, zera o ciclo no zero-a-zero (`ZERO_CICLO`). Opera apenas na janela B3 (`09:05–17:15 BRT`) e zera abertas às `17:15`.
- **EA `PonteMacB3` já anexado em `WING27` e `WDOF27`** no MT5 XP com Book DOM assinado (`modo_arquivo=on`).

---

## 4. Integração Kaggle (Nuvem — Conta `projetoquant`)
- **Dataset privado:** `https://www.kaggle.com/datasets/projetoquant/b3-ai-trader-kaggle`
- **Notebook privado:** `https://www.kaggle.com/code/projetoquant/otimizar-forex-e-ouro-b3-ai-trader`
- **1º resultado já obtido (`06:37 BRT`, pré-calibração):** `REVERSAO` venceu `NORMAL` em 100% das grades (`+168,3 bps` em `10/20 bps` vs `-195,2 bps` em `NORMAL`).
- **Comando único para atualizar tudo na nuvem (já inclui Forex + B3):**
  ```powershell
  C:\Users\Lucas\AppData\Local\Programs\Python\Python312\python.exe "C:\Users\Lucas\.config\freebuff-desktop\local-projects\136541f9-fcc1-4b51-854b-a41c700ff39f\scripts\rodar_no_kaggle.py"
  ```
- **Saídas baixadas automaticamente em:** `logs/kaggle_output/` (`resumo_kaggle.txt`, `melhores_parametros.json`, `grade_stop_alvo.csv`, `curva_capital.png`).

---

## 5. Checklist Sugerido para a Nova Conversa ("Dados de Mercado")
1. **Auditar Forex & Ouro pós-`06:53 BRT`:** puxar deals reais do MT5 Tickmill desde `06:53 BRT`, conferir Win Rate, PnL líquido (após comissão Raw), comportamento do filtro `EMA20/EMA60`, e confirmar que não houve mais entradas duplicadas em `USDCHF`.
2. **Auditar B3 Giro Hedge (`WING27` e `WDOF27`):** ler `b3:executor:giro` (Redis DB 1) + `dados/caminhos_b3/` após a abertura (`09:05–17:15 BRT`), medir TPs reais, zeragens `~0`, drawdown máximo intra-dia e impacto do book real da XP.
3. **Subir rodada limpa no Kaggle:** rodar `scripts/rodar_no_kaggle.py` com os dados do pregão completo (Forex + B3) e comparar a nova curva com a baseline das `06:37 BRT`.
4. **Decisão de evolução:** ajustar stops/alvos por ativo com base nos dados limpos e avaliar se o **Giro Hedge B3** já pode evoluir do modo simulado (`EXECUTOR_ENVIAR_MT5=0`) para envio na conta **DEMO Hedge XP (`50534540`)**.
