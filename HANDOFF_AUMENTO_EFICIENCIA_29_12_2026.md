# Handoff — Nova Conversa: Aumento de Eficiência (AI Trader)

> **Data de consolidação:** 29/12/2026 · ~23:20 BRT  
> **Pasta do projeto:** `C:\Users\Lucas\.config\freebuff-desktop\local-projects\136541f9-fcc1-4b51-854b-a41c700ff39f`  
> **Repositório GitHub:** `https://github.com/Mac101068/b3-ai-trader.git` (branch `main`, consolidada com `origin/correcoes-controles`)  
> **Python oficial:** `C:\Users\Lucas\AppData\Local\Programs\Python\Python312\python.exe` (NÃO usar venv de outros projetos)  
> **Objetivo da próxima conversa:** **Aumento de Eficiência** — analisar os resultados do pregão seguinte com o Auto-Calibrador em `AUTO`, `BE` antecipado, balanceamento Compra × Venda (Straddle) e trava pós-12:45 B3; implementar **saídas parciais automáticas (`2 / 1 / 1`)**, reduzir comissões no Forex e transformar ativos negativos (`USTEC`, `BTCUSD`, `WDOF27`) em positivos líquidos.

---

## 1. Segurança e Regras Obrigatórias

- **100% contas DEMO — nunca operar conta real:**
  - **Perfil 1 — Forex / Ouro / Índices EUA / BTC (Tickmill):** DEMO `25408677` (`USD`, `HEDGING`).
  - **Perfil 2 — B3 (XP Investimentos):** DEMO `50534540` (`BRL`, `HEDGING`).
- **Segredos protegidos no `.gitignore`:** `.env`, `.env.*` (`!.env.example`), `dados/caminhos/`, `dados/caminhos_b3/`, `dados/historico_pnl_diario*.json`, `dados/autocalibrador_log*.jsonl`, `dados/laboratorio.csv`, `.export_tmp/`, `logs/`, `tools/`.
- **Git:** nunca executar `git push` sem pedido explícito do usuário.
- **Idioma:** responder sempre em **português do Brasil**.

---

## 2. Arquitetura Vigente (2 Perfis Isolados · Mesmo Código · Redis Local Compartilhado)

| Recurso | Perfil 1 — Forex / Ouro / USTEC / BTC (`USD`) | Perfil 2 — B3 (`BRL`) |
|---|---|---|
| **Painel Web** | `http://localhost:8000/forex` | `http://localhost:8001/b3` |
| **Arquivo de ambiente** | `.env` | `.env.b3` |
| **Redis DB / Canais** | `db=0` · `b3:canal:*` | `db=1` · `b3xp:canal:*` |
| **Terminal MT5** | `C:\Program Files\Tickmill MT5 Terminal\terminal64.exe` | `C:\Program Files\MetaTrader 5 Terminal\terminal64.exe` |
| **Script oficial de subida** | `scripts/iniciar_app.ps1` | `scripts/iniciar_b3.ps1` |
| **Subida conjunta** | `scripts/iniciar_tudo.ps1 -Modo Ambos` | idem |
| **Histórico PnL Diário** | `dados/historico_pnl_diario.json` | `dados/historico_pnl_diario_b3.json` |
| **CSV do Laboratório** | `dados/laboratorio.csv` (`3.053` linhas em 29/12) | idem |

---

## 3. Consolidação Completa do que Foi Entregue até 29/12/2026

### A. Auditoria de Lucratividade (`3.053` trades reais) & Ajustes Aplicados
- **Achados principais da auditoria (`dados/laboratorio.csv` + `historico_pnl_diario*.json`):**
  1. **80% a 93,8% dos trades perdedores ficaram positivos (`MFE > 0`) antes de fechar no prejuízo** (`USTEC 91,3%`, `BTCUSD 89,4%`, `WING27 93,6%`, `XAUUSD 93,8%`).
  2. **Horário da tarde na B3 devolvia todo o lucro da manhã:**
     - `WING27` manhã (`< 12:45 BRT`, `n=163`): **`+2.047,07 pts`** (com regras `4x 2/1/1`: **`+2.529,92 pts`**) vs tarde (`>= 12:45 BRT`, `n=236`): **`-2.309,69 pts`**.
     - `WDOF27` tarde (`>= 12:45 BRT`): `-136,03 pts` (**91%** da perda após 13h BRT).
  3. **Comissões no Forex:** `US$ 1.874,34` em 12 dias de giro intenso, enquanto a B3 fechou positiva em todos os dias operados (`+R$ 2.169,00`).
- **Correções aplicadas:**
  - `core_engine/seguranca_usd.py` + Redis (`b3:config:seguranca` em `db=0` e `db=1`): `BE` antecipado e `Trailing` reduzido:
    - `XAUUSD`: `1.5 / 3.5 / 1.2` · `USTEC`: `1.0 / 2.5 / 0.8` · `US500`: `1.5 / 3.0 / 1.0` · `BTCUSD`: `1.0 / 2.5 / 0.9` · `Forex`: `2.5 / 5.0 / 2.0` · `WIN`: `12.0 / 25.0 / 9.0` · `WDO`: `20.0 / 40.0 / 15.0`.
  - `.env.b3`: `EXECUTOR_BE_GATILHO_WIN=50`, `EXECUTOR_BE_PROTECAO_WIN=10`, `EXECUTOR_BE_GATILHO_WDO=2`, `EXECUTOR_BE_PROTECAO_WDO=0.5`, `EXECUTOR_TS_GATILHO_WIN=120`, `EXECUTOR_TS_DISTANCIA_WIN=40`.
  - `core_engine/executor.py`: adicionada trava `_fora_janela_b3_entrada(ativo)` (padrão `EXECUTOR_B3_HORA_LIMITE_ENTRADA=12:45` BRT) bloqueando novas entradas em `WIN/WDO/IND/DOL` à tarde, mantendo gestão/fechamento de posições abertas.
  - `scripts/coletor_laboratorio.py` e `backend_api/laboratorio.py`: regras `BE em P1` + `--reprocessar` no CSV (`3.053` linhas) + card **Histórico Real (CSV)** na aba Laboratório.

### B. Balanceamento Compra × Venda & Destravamento dos Ativos Lentos
- `.env` (Forex):
  - Incluídos `US500,AUDUSD,USDCHF,USDJPY` em `EXECUTOR_GIRO_ATIVOS`.
  - `MAX_LADO=3` padronizado; `EXECUTOR_GIRO_FILTRO_EXAUSTAO=0` e `EXECUTOR_GIRO_MACD_FILTRO=0`.
  - `EXECUTOR_GIRO_HEDGE_STRADDLE_<ATIVO>=1` ativado em `XAUUSD, GBPUSD, EURUSD, AUDUSD, AUDCAD, USDCAD, USDCHF, USDJPY, US500`.
  - Bricks calibrados (`.env` e `b3:config:renko` `db=0`): `EURUSD=0.0003`, `GBPUSD=0.0004`, `USDCAD=0.0004`, `AUDCAD=0.0004`, `USDCHF=0.0003`, `USDJPY=0.05`, `AUDUSD=0.0004`.
  - `EXECUTOR_MACD_HIST_MIN_BPS=0.35`.
- `.env.b3` (B3):
  - `EXECUTOR_GIRO_FILTRO_EXAUSTAO=0`, `EXECUTOR_GIRO_MACD_FILTRO=0`, `EXECUTOR_GIRO_HEDGE_STRADDLE_WING27=1`, `EXECUTOR_GIRO_HEDGE_STRADDLE_WDOF27=1`.

### C. Auto-Calibrador `AUTO` + Mercado Fechado + Velas M1 do MT5
- `core_engine/auto_calibrador.py`: adicionado estado `FECHADO` (evita classificar mercado fechado/feriado com spread largo como `EXTREMO`).
- Redis `db=0` e `db=1`: `b3:config:autocalibrador` ativado em **`AUTO`** com `pausar_extremo=True`.
- `core_engine/executor.py`: adicionado `_ler_velas_m1_mt5_sync` em `monitorar_mt5()` puxando até 500 candles M1 via `copy_rates_from_pos` quando o mercado está fechado/recém-iniciado (validado na B3 `29/12` com `300` velas de `WDOF27`, `WING27` e `WINJ27`).
- `core_engine/ponte_macos.py`: corrigido `WRONGTYPE` em `ler_config_renko()` suportando `b3:config:renko` como Hash ou String.

### D. Boleta ProfitChart, Remoção de Ordens e Controles do Operador (`origin/correcoes-controles`)
- `core_engine/executor.py` + `backend_api/main.py` + `frontend_web/app.js`:
  - Resposta imediata na boleta via `RPUSH`/`BLPOP` (sem polling de 50 ms), `_ler_mt5()` em background, retry automático em `REQUOTE`/`PRICE_CHANGED`/`PRICE_OFF`, fila `boletaFila` no frontend e `_com_lock_mt5` sem `mt5.shutdown()` indevido.
- `frontend_web/estudos_chart.js`: habilitado botão `×` / `REMOVER?` para ordens `PENDENTE` no gráfico (`?v=20261225a`).
- Merge de `origin/correcoes-controles`: pânico confirmado + desbloqueio, pânico/`operar` parando o Giro, `ZERAR` do EA sem fechar ordens manuais (`PonteMacB3.mq5`), relatório diário e testes (`37/37` passando em `test_auto_calibrador.py`, `test_giro_renko.py`, `test_seguranca_usd.py`, `test_otimizador_renko.py`).

---

## 4. Pendências e Roteiro para "Aumento de Eficiência"

1. **Avaliar o resultado real do pregão de amanhã (`30/12`)** com `Auto-Calibrador=AUTO`, `BE` antecipado, `Straddle` e trava pós-`12:45` BRT na B3 (`scripts/relatorio_diario.py` + `scripts/coletor_laboratorio.py`).
2. **Implementar saídas parciais automáticas reais (`2 / 1 / 1`) no `executor.py` / `giro_renko.py`:**
   - Hoje o executor abre 1 ordem cheia sem split automático de parciais. Implementar fechamento parcial (`MT5` `TRADE_ACTION_DEAL` com volume parcial na P1 + move SL para BE positivo + P2 + trailing no restante) permitirá replicar ao vivo os ganhos simulados (`+2.529 pts` no `WING27` manhã, `+8.81 pts` no `XAUUSD`).
3. **Eficiência de custos no Forex (comissões vs ganho):**
   - Medir relação `comissão / lucro bruto` por ativo após a redução de bricks e ativação do Straddle; desativar ou aumentar brick mínimo nos pares onde a comissão superar 30% do bruto.
4. **Filtros de horário/sessão no Forex (`USTEC`, `BTCUSD`, `XAUUSD`):**
   - Na auditoria de 29/12, `USTEC` perdeu mais nas horas `15h`, `19h`, `20h` UTC e `BTCUSD` em `10h`, `11h`, `18h` UTC. Validar se uma janela de horário ou filtro de regime reduz o drawdown.
5. **Manutenção pendente:**
   - Recompilar `mql5_bridge/PonteMacB3.mq5` no MetaEditor (Tickmill e XP) para ativar no EA a proteção de `ZERAR` sem fechar ordens manuais.
   - Reiniciar os dois perfis (`scripts/iniciar_tudo.ps1 -Modo Ambos`) para carregar todas as atualizações de `.env`, `.env.b3` e `executor.py`.
   - Opcional: apontar o atalho da Área de Trabalho `B3 AI Trader - Iniciar.lnk` para `iniciar_tudo.ps1 -Modo Ambos`.
