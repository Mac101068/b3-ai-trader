# Freebuff - Alterações Recentes

## Resumo
Esta atualização corrige equalização de lotes, expõe alertas via API, otimiza o giro Renko e adiciona monitoramento de diagnóstico.

## O Que Mudou

### 1. Equalização de Lote (LOTE POR ATIVO)
- **core_engine/executor.py**: Adicionado `LOTE_POR_ATIVO` e `LOTES_PADRAO_POR_ATIVO` com defaults por ativo:
  - XAUUSD=0.01, forex=0.1, índices=1.0, BTCUSD=0.01
- **core_engine/giro_renko.py**: Mesmo padrão `lote_por_ativo` com defaults idênticos.
- Override via env: `EXECUTOR_LOTE_<ATIVO>` ou `EXECUTOR_GIRO_LOTE_<ATIVO>`.
- **frontend_web/index.html**: `UNIDADES_CONTRATO` e `LOTES_MT5_FRONT` atualizados para cálculo de PnL em USD correto por ativo.

### 2. Otimização do Giro Renko
- **core_engine/giro_renko.py**: Alvo 5→20 pontos, stop 20→5 pontos, blocos 2→1, cooldown 30→90 s.
- **scripts/otimizar_giro.py**: Script criado comparando parâmetros old vs new com sensibilidade de win rate.
- **.env.example**: Atualizado com novos parâmetros giro (`EXECUTOR_GIRO_ALVO_PONTOS`, `EXECUTOR_GIRO_STOP_PONTOS`, `EXECUTOR_GIRO_BLOCOS`, `EXECUTOR_GIRO_COOLDOWN_S`).
- Redis `b3:executor:giro`: atualizado para alvo=20, stop=5, blocos=1, cooldown=90.

### 3. Alertas para Operador
- **backend_api/main.py**: Adicionada função `_gerar_alertas(redis)` que retorna lista de alertas (ALERT, INFO, STAT).
- **backend_api/main.py**: Endpoint `GET /api/alertas` criado e testado (retorna JSON `{"alertas": [...], "gerado_em": "..."}`).
- **frontend_web/index.html**: Seção "Alertas para o Operador" adicionada no topo da aba Painel com div `#alertas-lista` e botão "Atualizar".
- Função JS `carregarAlertas()` implementada com fetch de `/api/alertas` e renderização colorida por tipo.
- Polling periódico a cada 5 segundos adicionado ao setInterval existente.
- Chamada inicial no `carregarStatusInicial()`.

### 4. Diagnóstico e Limpeza
- **scripts/diagnostico_operador.py**: Script CLI verifica executor, stop financeiro USD, ativos pausados, giro Renko, posições abertas, taxa de acerto, ativos autorizados, conta demo.
- **dados/caminhos/**: 484 arquivos removidos (7,4 MB liberados) para reduzir processamento.
- Item de limpeza automática a cada período planejado para `dados/caminhos/`.

### 5. Compilação e Testes
- **core_engine/executor.py**: Compile OK.
- **core_engine/giro_renko.py**: Compile OK.
- Frontend UNIDADES_CONTRATO verificado.

## Parâmetros de Ambiente (.env.example)
```
EXECUTOR_ENVIAR_MT5=1
EXECUTOR_CONTA_DEMO=25408677
EXECUTOR_GIRO_ALVO_PONTOS=20
EXECUTOR_GIRO_STOP_PONTOS=5
EXECUTOR_GIRO_BLOCOS=1
EXECUTOR_GIRO_COOLDOWN_S=90
EXECUTOR_LOTE_XAUUSD=0.01
EXECUTOR_LOTE_USDBRL=1.0
EXECUTOR_LOTE_AUDUSD=0.1
EXECUTOR_LOTE_AUDCAD=0.1
EXECUTOR_LOTE_USDCHF=0.1
```

## Contas e Endpoints
- MT5: conta 25408677, demo, moeda USD.
- Backend: `http://127.0.0.1:8000` (Docker container).
- Redis: `redis://127.0.0.1:6379/0`.
- Endpoint `/api/alertas` testado e funcionando.

## Decisões Importantes
- Ordens apenas na demo 25408677; conta real bloqueada.
- Stop financeiro em USD editável (`stop_financeiro_usd`, padrão 10.0).
- PnL realizado sempre em valor financeiro (US$), nunca em bps.
- Zerar pelo card instantâneo, sem confirmação.
- Giro: ordens limit a cada 10 pontos, 2 blocos, entra 1 ordem e sai com 5 pontos; não interfere na ordem de entrada.
- EA recompilado não pode reiniciar o terminal sem o usuário pedir.
- Equalização de lote: XAUUSD muito pesado em relação à ordem de entrada.

## Arquivos Modificados (resumo)
- `backend_api/main.py` - `_gerar_alertas()` e endpoint `/api/alertas`
- `core_engine/executor.py` - `LOTE_POR_ATIVO`, `LOTES_PADRAO_POR_ATIVO`
- `core_engine/giro_renko.py` - parâmetros otimizados, `lote_por_ativo`
- `frontend_web/index.html` - seção de alertas, `UNIDADES_CONTRATO`, `LOTES_MT5_FRONT`
- `.env.example` - novos parâmetros de giro e lotes por ativo
- `scripts/diagnostico_operador.py` - novo script CLI
- `scripts/otimizar_giro.py` - novo script de comparação
- `dados/caminhos/` - removido (limpeza)