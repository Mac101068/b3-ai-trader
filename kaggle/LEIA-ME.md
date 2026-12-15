# Teste do lado Python no Kaggle

O Kaggle roda a parte Python do stack. O MT5 nao roda la.

## Passos

1. No Kaggle: **Datasets > New Dataset** e envie `b3-ai-trader.zip`. Marque como **privado**.
2. **Notebooks > New Notebook**. Em **Settings**:
   - Accelerator: **None**
   - Internet: **On** (precisa de conta verificada por telefone)
3. **File > Import Notebook** e escolha `b3_ai_trader_kaggle.ipynb`.
4. **Add Input** e anexe o dataset `b3-ai-trader`.
5. Rode as celulas em ordem.

## O que sobe

| Processo | Papel |
| --- | --- |
| redis-server | mesmo papel do Docker no Mac |
| `injetor_cripto.py` | le a Binance e grava `ponte_tele_BTCUSD.json` |
| `ponte_macos.py` | le a pasta, canoniza o ativo e publica no Redis |
| `executor.py` | decide em modo simulado (`EXECUTOR_ENVIAR_MT5=0`) |
| `http.server 5500` | painel estatico de `frontend_web/` |

O ativo de teste e so **BTCUSD**, porque e o unico que tem telemetria sem o MT5.

## O que nao funciona

- **USTEC e USDBRL**: a cotacao vem do MT5, que nao existe no Kaggle.
- **Backend FastAPI** (`/api/*`): nao sobe aqui, entao o painel aparece sem dados da API.
- **Ordens reais**: `EXECUTOR_ENVIAR_MT5=0` e nao ha pasta do MT5.

## Divisao recomendada (MT5 aqui, processamento no Kaggle)

Para melhorar o processamento sem perder o MT5:

- **No Mac (aqui)**: MT5, `ponte_macos.py`, `executor.py` com `EXECUTOR_ENVIAR_MT5=1` (ordens reais), `backend_api`, painel. Estes dependem do Wine/MT5 e do book local.
- **No Kaggle**: analise pesada (`testar_saidas.py`, `medir_efeito.py`), agente Gemini (precisa de internet) e executor simulado para BTCUSD. Estes nao precisam do MT5.
- **Comunicacao**: use um Redis na nuvem (ex.: Upstash) compartilhado. Defina `REDIS_URL` no `.env` do Mac e na variavel de ambiente do notebook Kaggle com a mesma URL. O notebook le `REDIS_URL` do ambiente (celula 2).
- **Dados**: rode `exportar_para_kaggle.py` no Mac para gerar `b3-ai-trader-kaggle.zip` com `dados/caminhos` e `estado_redis.json`. Envie como dataset privado no Kaggle. De volta, copie os resultados (novos JSON de caminho ou tabelas) para o Mac.

Limites do Kaggle (sessao de 12 h, fecha em 20-60 min sem interacao, sem porta de entrada) impedem operar de verdade; use apenas para analise e teste de logica.

## Limites que impedem operar

- sessao maximo de 12 h; sem interacao cai em 20 a 60 min;
- sem porta de entrada: o painel so aparece com tunel (celula 4);
- `/kaggle/working` so persiste se voce salvar a versao do notebook.
