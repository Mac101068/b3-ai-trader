# Gerenciamento de Ordens Manuais (B3 & Forex · Contas DEMO HEDGING)

> Guia operacional e técnico das regras implementadas para ordens manuais (`origem: MANUAL`, `magic: 0`, comentário `BoletaManual`) no **B3 AI Trader**.

---

## 1. Contas e Isolamento (100% DEMO · HEDGING)

| Perfil | Corretora | Conta DEMO | Moeda | Modo |
|---|---|---|---|---|
| **Forex / Ouro / Índices EUA / BTC** | Tickmill | `25408677` | `USD` | `HEDGING` |
| **B3 (Mini Índice / Mini Dólar)** | XP Investimentos | `50534540` | `BRL` | `HEDGING` |

- Em contas **HEDGING**, ordens compradas e vendidas coexistem de forma independente.
- O encerramento automático ou manual por **`×`** no gráfico fecha **exclusivamente o `ticket`** (ou apenas o lado daquela estratégia via `_fechar_lado_telemetria_mt5_sync`), **nunca** encerrando posições do lado oposto nem ordens manuais (`magic = 0`).

---

## 2. Isolamento vs. Saídas Parciais Automáticas (`2 / 1 / 1`) para Ordens Manuais

> **Regra vigente:** Ordens manuais (`origem: MANUAL`, `magic: 0`) são **isoladas por padrão** do gerenciamento automático do robô (`EXECUTOR_PARCIAIS_MANUAIS_ATIVO=0`). O robô **não** fecha parciais nem move Stop Loss de ordens manuais automaticamente.

Caso deseje reativar o gerenciamento automático de parciais (`2 / 1 / 1`) em ordens manuais com **lote divisível** (`>= 2 × volume_min`, ex.: **4 contratos** na B3 ou **>= 0.02** no Forex), basta definir `EXECUTOR_PARCIAIS_MANUAIS_ATIVO=1` no `.env` / `.env.b3`. Quando ativado, o executor (`core_engine/executor.py`) registra o ticket em `b3:executor:parciais_manuais` e gerencia:

1. **P1 (`50%` do lote inicial — ex.: `2` de `4` contratos):**
   - Dispara quando o lucro equivalente ao `lote_inicial` atinge **`break_even_usd`** (regra do ativo em `core_engine/seguranca_usd.py` / `b3:config:seguranca`).
   - Fecha `50%` a mercado via `_fechar_parcial_mt5_sync(..., motivo="parcial_p1")`.
   - Move o Stop Loss físico do ticket para **Break-Even positivo** (`_mover_stop_ticket_mt5_sync`).
2. **P2 (`25%` do lote inicial — ex.: `1` de `4` contratos):**
   - Dispara quando o lucro equivalente atinge **`trailing_gatilho_usd`**.
   - Fecha `25%` a mercado via `_fechar_parcial_mt5_sync(..., motivo="parcial_p2")`.
3. **Lote restante (`25%` — ex.: `1` contrato):**
   - Permanece aberto protegido pelo Stop Loss em BE positivo (ou TP/fechamento manual do operador).
4. **Lotes indivisíveis** (`1` contrato na B3 ou `0.01` no Forex):
   - Não entram em split parcial; seguem apenas com SL/TP definidos pelo operador.

### Variáveis de controle (`.env` / `.env.b3`)
- `EXECUTOR_PARCIAIS_MANUAIS_ATIVO=0` (**padrão atual**: ordens manuais 100% isoladas do robô; defina `1` para reativar parciais automáticas em ordens manuais)
- `EXECUTOR_PARCIAIS_ATIVO=1` (`0` desliga nas ordens automáticas)
- `EXECUTOR_PARCIAL_P1_FRACAO=0.50`
- `EXECUTOR_PARCIAL_P2_FRACAO=0.25`
- **Importante (B3):** `scripts/iniciar_b3.ps1` sobe por padrão com `EXECUTOR_ENVIAR_MT5=0` (simulado). Para o executor enviar as parciais reais no MT5 da B3, é necessário `EXECUTOR_ENVIAR_MT5=1`.

---

## 3. Visualização e Controles no Gráfico (`frontend_web/app.js`)

- **Entrada Manual (`MAN C/V`):** exibida em verde (compra) ou vermelho (venda) com lote total e PnL flutuante (ou `PM` quando há `>= 2` ordens no mesmo lado).
- **Linhas de Parciais Projetadas:**
  - **`PARCIAL P1 (50%)`** (azul-ciano tracejada `#38bdf8`) — aparece automaticamente ao abrir a ordem divisível e some após executar a P1.
  - **`PARCIAL P2 (25%)`** (azul-ciano pontilhada `#38bdf8`) — permanece visível até executar a P2.
- **Stop Loss (`STOP` âmbar) e Take Profit (`TP` azul-ciano):** podem ser arrastados diretamente no gráfico ou removidos com `×` (`REMOVER?`) sem fechar a posição.
- **Encerramento seletivo vs global:**
  - **Botão `×` (`FECHAR?`) na linha de entrada:** fecha **somente** o(s) ticket(s) daquela linha/lado via `/api/mt5/posicao/fechar` (`FECHAR_TICKET_MT5`).
  - **Botão `Zerar` da boleta manual (`/api/mt5/manual/zerar`):** fecha **todas** as posições manuais (`magic = 0`) do ativo selecionado.

---

## 4. Boas Práticas de Gestão de Risco (Lições da Auditoria de 30/12/2026)

1. **Resultados comprovados com parciais `2/1/1`:**
   - Em `30/12/2026`, as ordens manuais com parciais alcançaram **WR `94,2%` (`+R$ 1.436,00`)** na B3 e **WR `89,1%` (`+US$ 1.703,57`)** no Forex.
2. **Nunca operar sem Stop Loss:**
   - Na mesma data, o acúmulo de posições manuais sem stop em `BTCUSD` gerou **-US$ 14.847,94** de flutuante no Forex, anulando o lucro realizado positivo do dia.
3. **Evitar empilhamento excessivo no mesmo lado:**
   - Respeitar limite máximo de exposição por ativo/lado e utilizar o botão `×` da linha no gráfico sempre que quiser reduzir ou encerrar apenas um lado em conta Hedge.
