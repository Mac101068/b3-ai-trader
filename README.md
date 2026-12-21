# B3 AI Trader

Painel web, executor e ponte MT5 para trading automatizado.

## Rodar no Windows

### 1. Pasta de arquivos do MT5
O MT5 nativo do Windows grava os arquivos do EA em:

```
%APPDATA%\MetaQuotes\Terminal\<ID>\MQL5\Files
```

A ponte, o executor e o injetor acham essa pasta automaticamente
(`core_engine/caminhos_mt5.py` escolhe o terminal com o log mais novo).
Para forçar outra pasta, defina `PONTE_DIR_MT5`.

### 2. Instalar o EA no MT5
1. Copie `mql5_bridge\PonteMacB3.mq5` para
   `%APPDATA%\MetaQuotes\Terminal\<ID>\MQL5\Experts\`.
2. Abra o MetaEditor (`F4` no MT5), compile o arquivo e reinicie o terminal.
3. Abra um gráfico por ativo e arraste o EA `PonteMacB3` para cada gráfico.
   O EA usa caminhos relativos (`MQL5\Files`), então funciona sem ajuste.

### 3. Configurar o `.env`
Copie `.env.example` para `.env` e ajuste a senha do Postgres.

### 4. Subir Redis, backend e painel
Pré-requisito: Docker Desktop para Windows instalado e aberto.

```powershell
# Redis no host (porta 6379)
docker run -d --name b3-redis --restart unless-stopped -p 6379:6379 redis:7-alpine

# TimescaleDB + backend (que já serve o painel em /frontend)
docker compose up -d --build
```

Painel: `http://127.0.0.1:8000`.
API de teste: `http://127.0.0.1:8000/api/status`.

### 5. Rodar a ponte e o executor (fora do Docker)
```powershell
pip install redis python-dotenv httpx
$env:REDIS_URL = "redis://127.0.0.1:6379/0"
python -u core_engine/ponte_macos.py
# outro terminal:
python -u core_engine/executor.py
```

### 6. Injetor de cripto (opcional, BTCUSD)
```powershell
python -u core_engine/injetor_cripto.py
```

## Testes e lint

```powershell
pip install -r backend_api/requirements-dev.txt
python -m pytest
ruff check .
```

Os testes ficam em `tests/` e nao precisam de Redis nem de MT5. O workflow
`.github/workflows/ci.yml` roda lint, `py_compile` e pytest a cada push/PR.

## Rodar no Mac

1. Redis rodando em 127.0.0.1:6379.
2. `docker compose up -d` (backend + TimescaleDB).
3. Executor: `EXECUTOR_ENVIAR_MT5=1 ./.venv/bin/python -u core_engine/executor.py`.
4. Painel: `http://<ip-do-mac>:8000`.
