# B3 AI Trader

Painel web, executor e ponte MT5 para trading automatizado.

## Rodar no Mac (atual)
1. Redis rodando em 127.0.0.1:6379.
2. `docker compose up -d` (backend + TimescaleDB).
3. Executor: `EXECUTOR_ENVIAR_MT5=1 ./.venv/bin/python -u core_engine/executor.py`.
4. Painel: `http://<ip-do-mac>:8000`.

## Rodar no Windows
- MT5 roda nativo (sem Wine). Ajustar caminhos em `mql5_bridge/` e `core_engine/ponte_macos.py`.
- Backend e frontend iguais: `docker compose up -d`.
- Redis pode rodar via WSL ou Docker.