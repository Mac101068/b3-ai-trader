"""API de controle e telemetria do B3 AI Trader."""

import json
import logging
import os
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.staticfiles import StaticFiles
from redis import asyncio as aioredis

from models import ComandoControle, ConfiguracaoRisco

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("backend_api")

REDIS_URL = os.getenv("REDIS_URL", "redis://redis:6379/0")
CHAVE_CONFIG_RISCO = "b3:config:risco"
# Hash ativo -> ultimo payload de telemetria, para o painel abrir com estado.
CHAVE_ESTADO_TELEMETRIA = "b3:estado:telemetria"
CHAVE_ESTADO_IA = "b3:estado:ia"
# Contadores e posicoes abertas do executor em modo simulado.
CHAVE_EXECUTOR_ESTATISTICAS = "b3:executor:simulado"
CHAVE_EXECUTOR_ABERTAS = "b3:executor:abertas"
CHAVE_EXECUTOR_DECISOES = "b3:executor:decisoes"
# Historico por ativo gravado pelo executor (o global so tem as 500 ultimas).
CHAVE_EXECUTOR_DECISOES_ATIVO = "b3:executor:decisoes:ativo:"
CANAL_COMANDOS = "b3:canal:comandos"
CANAL_TELEMETRIA = "b3:canal:telemetria"

redis_client: Optional[aioredis.Redis] = None


def get_redis() -> aioredis.Redis:
    if redis_client is None:
        raise HTTPException(status_code=503, detail="Cliente Redis não inicializado")
    return redis_client


def _decodificar(valor: Optional[str]) -> Optional[Any]:
    if not valor:
        return None
    try:
        return json.loads(valor)
    except json.JSONDecodeError:
        return None


async def _ler_estado_ia(redis: aioredis.Redis) -> Optional[dict]:
    """Ultima analise publicada pelo agente Gemini (pode nao existir)."""
    dados = _decodificar(await redis.get(CHAVE_ESTADO_IA))
    return dados if isinstance(dados, dict) else None


def _numero(valor: Optional[str]) -> float:
    try:
        return float(valor)  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return 0.0


async def _ler_executor(redis: aioredis.Redis) -> Optional[dict]:
    """Estatisticas do executor simulado (None enquanto ele nao rodou)."""
    try:
        bruto = await redis.hgetall(CHAVE_EXECUTOR_ESTATISTICAS)
        abertas = await redis.hlen(CHAVE_EXECUTOR_ABERTAS)
    except Exception as exc:
        logger.warning("nao consegui ler as estatisticas do executor: %s", exc)
        return None
    if not bruto:
        return None

    acertos = _numero(bruto.get("acertos"))
    erros = _numero(bruto.get("erros"))
    decididas = acertos + erros  # expirado nao conta como acerto nem erro
    return {
        "entradas": int(_numero(bruto.get("entradas"))),
        "acertos": int(acertos),
        "erros": int(erros),
        "expirados": int(_numero(bruto.get("expirados"))),
        "abertas": int(abertas or 0),
        "taxa_acerto_pct": round(acertos / decididas * 100.0, 2) if decididas else 0.0,
        "pnl_bps_total": round(_numero(bruto.get("pnl_bps_total")), 2),
        "pnl_bps_medio": round(_numero(bruto.get("pnl_bps_medio")), 2),
        "atualizado_em": bruto.get("atualizado_em"),
    }


async def _montar_snapshot(redis: aioredis.Redis) -> dict:
    """Estado atual para o cliente que acabou de conectar (ou recarregou)."""
    telemetria: Dict[str, dict] = {}
    for ativo, bruto in (await redis.hgetall(CHAVE_ESTADO_TELEMETRIA)).items():
        payload = _decodificar(bruto)
        if isinstance(payload, dict):
            telemetria[ativo] = payload
    return {
        "tipo": "snapshot",
        "telemetria": telemetria,
        "ia": await _ler_estado_ia(redis),
        "executor": await _ler_executor(redis),
    }


@asynccontextmanager
async def lifespan(app: FastAPI):
    global redis_client
    redis_client = aioredis.from_url(REDIS_URL, decode_responses=True)
    try:
        await redis_client.ping()
        logger.info("Conectado ao Redis em %s", REDIS_URL)
    except Exception as exc:  # pragma: no cover - depende do ambiente
        logger.warning("Redis indisponível na inicialização: %s", exc)
    yield
    await redis_client.aclose()
    redis_client = None


app = FastAPI(title="B3 AI Trader - Backend API", version="0.1.0", lifespan=lifespan)

# CORS liberado: o dashboard pode rodar em qualquer origem durante o desenvolvimento.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["*"],
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.get("/api/status")
async def obter_status() -> dict:
    """Estado da API, do Redis e da configuração de risco persistida."""
    redis = get_redis()
    try:
        await redis.ping()
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Redis indisponível: {exc}") from exc

    configuracao_bruta = await redis.get(CHAVE_CONFIG_RISCO)
    configuracao = json.loads(configuracao_bruta) if configuracao_bruta else None

    return {
        "status": "ok",
        "redis": "conectado",
        "servico": "backend_api",
        "configuracao_risco": configuracao,
    }


@app.post("/api/configuracao")
async def salvar_configuracao(configuracao: ConfiguracaoRisco) -> dict:
    """Persiste a configuração de risco e notifica o executor via pub/sub."""
    redis = get_redis()
    payload = configuracao.model_dump()
    comando = ComandoControle(acao="ATUALIZAR_CONFIGURACAO", configuracao=configuracao)

    try:
        await redis.set(CHAVE_CONFIG_RISCO, json.dumps(payload))
        assinantes = await redis.publish(CANAL_COMANDOS, comando.model_dump_json())
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Falha ao falar com o Redis: {exc}") from exc

    return {
        "status": "salvo",
        "chave": CHAVE_CONFIG_RISCO,
        "canal": CANAL_COMANDOS,
        "assinantes_notificados": assinantes,
        "configuracao": payload,
    }


@app.post("/api/controle/panico")
async def acionar_panico() -> dict:
    """Envia o comando de zerar posições e bloquear novas entradas."""
    redis = get_redis()
    comando = ComandoControle(acao="ZERAR_E_BLOQUEAR")

    try:
        assinantes = await redis.publish(CANAL_COMANDOS, comando.model_dump_json())
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Falha ao falar com o Redis: {exc}") from exc

    logger.warning("Comando de pânico publicado em %s", CANAL_COMANDOS)
    return {
        "status": "comando_enviado",
        "acao": comando.acao,
        "canal": CANAL_COMANDOS,
        "assinantes_notificados": assinantes,
    }


@app.get("/api/telemetria")
async def obter_telemetria() -> dict:
    """Ultimo payload de cada ativo + estado da IA (para debug e polling)."""
    redis = get_redis()
    try:
        snapshot = await _montar_snapshot(redis)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Falha ao falar com o Redis: {exc}") from exc
    return {
        "telemetria": snapshot["telemetria"],
        "ia": snapshot["ia"],
        "servidor_em": datetime.now(timezone.utc).isoformat(),
    }


async def _ler_todas_decisoes(redis: aioredis.Redis, limit: int) -> list:
    """Junta o historico por ativo; o global entra so para ativos sem historico proprio."""
    por_lista = max(1, min(limit, 500))
    finais = []
    cobertos = set()
    try:
        async for chave in redis.scan_iter(match=f"{CHAVE_EXECUTOR_DECISOES_ATIVO}*"):
            nome = chave.decode() if isinstance(chave, bytes) else str(chave)
            alvo = nome[len(CHAVE_EXECUTOR_DECISOES_ATIVO):].upper()
            itens = await redis.lrange(nome, -por_lista, -1)
            if not itens:
                continue
            cobertos.add(alvo)
            for item in itens:
                decodificado = _decodificar(item)
                if isinstance(decodificado, dict):
                    finais.append(decodificado)
        globais = await redis.lrange(CHAVE_EXECUTOR_DECISOES, -por_lista, -1)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Falha ao falar com o Redis: {exc}") from exc

    for item in globais:
        decodificado = _decodificar(item)
        if not isinstance(decodificado, dict):
            continue
        if str(decodificado.get("ativo") or "").upper() in cobertos:
            continue
        finais.append(decodificado)

    finais.sort(key=lambda d: str(d.get("ts") or ""))
    return finais


@app.get("/api/operacoes")
async def obter_operacoes(limit: int = 100, ativo: Optional[str] = None, todos: bool = False) -> dict:
    """Lista as decisoes do executor simulado (mais recentes por ultimo) e posicoes abertas."""
    redis = get_redis()
    alvo = str(ativo or "").strip().upper()
    try:
        abertas_raw = await redis.hgetall(CHAVE_EXECUTOR_ABERTAS)
        stats_raw = await redis.hgetall(CHAVE_EXECUTOR_ESTATISTICAS)
        if todos and not alvo:
            decisoes = await _ler_todas_decisoes(redis, limit)
        else:
            chave = f"{CHAVE_EXECUTOR_DECISOES_ATIVO}{alvo}" if alvo else CHAVE_EXECUTOR_DECISOES
            bruto = await redis.lrange(chave, -max(1, min(limit, 500)), -1)
            decisoes = [
                decodificado
                for decodificado in (_decodificar(item) for item in bruto)
                if isinstance(decodificado, dict)
            ]
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Falha ao falar com o Redis: {exc}") from exc

    abertas = {}
    for ativo, serializado in abertas_raw.items():
        decodificado = _decodificar(serializado)
        if isinstance(decodificado, dict):
            abertas[ativo] = decodificado

    return {
        "decisoes": decisoes,
        "abertas": abertas,
        "estatisticas": stats_raw,
        "servidor_em": datetime.now(timezone.utc).isoformat(),
    }


@app.websocket("/ws/telemetria")
async def websocket_telemetria(websocket: WebSocket) -> None:
    """Repassa a telemetria ao vivo e o estado inicial ao conectar."""
    await websocket.accept()

    redis = get_redis()
    pubsub = redis.pubsub()
    await pubsub.subscribe(CANAL_TELEMETRIA)
    logger.info("Cliente conectado em /ws/telemetria")
    ultima_ia: Optional[str] = None
    ultimo_executor: Optional[str] = None

    try:
        # Sem isto o painel fica vazio ate o proximo tick (ou para sempre, se
        # o EA estiver parado). O snapshot tambem carrega a IA ja publicada.
        snapshot = await _montar_snapshot(redis)
        ultima_ia = json.dumps(snapshot["ia"], sort_keys=True)
        ultimo_executor = json.dumps(snapshot["executor"], sort_keys=True)
        if snapshot["telemetria"] or snapshot["ia"] is not None or snapshot["executor"]:
            await websocket.send_text(json.dumps(snapshot))

        while True:
            mensagem = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
            if mensagem is not None and mensagem["type"] == "message":
                dados = mensagem["data"]
                payload = _decodificar(dados)
                if isinstance(payload, dict) and payload.get("ativo"):
                    # Carimba o horario de chegada no servidor (o painel usa
                    # isso como frescor) e guarda o ultimo payload por ativo.
                    payload["recebido_em"] = datetime.now(timezone.utc).isoformat()
                    dados = json.dumps(payload)
                    await redis.hset(
                        CHAVE_ESTADO_TELEMETRIA,
                        str(payload["ativo"]).strip().upper(),
                        dados,
                    )
                await websocket.send_text(dados)

            # A IA nao tem canal proprio garantido: compara a chave a cada
            # volta (1 s) e empurra so quando o agente publica algo novo.
            ia = await _ler_estado_ia(redis)
            ia_serializada = json.dumps(ia, sort_keys=True)
            if ia_serializada != ultima_ia:
                ultima_ia = ia_serializada
                await websocket.send_text(json.dumps({"tipo": "ia", "ia": ia}))

            # O executor tambem escreve por hash, sem canal proprio: mesma
            # comparacao periodica para o card acompanhar sem recarregar.
            executor = await _ler_executor(redis)
            executor_serializado = json.dumps(executor, sort_keys=True)
            if executor_serializado != ultimo_executor:
                ultimo_executor = executor_serializado
                await websocket.send_text(
                    json.dumps({"tipo": "executor", "executor": executor})
                )
    except WebSocketDisconnect:
        logger.info("Cliente desconectado de /ws/telemetria")
    except Exception as exc:  # pragma: no cover - depende do ambiente
        logger.warning("Encerrando WebSocket de telemetria: %s", exc)
    finally:
        await pubsub.unsubscribe(CANAL_TELEMETRIA)
        await pubsub.aclose()


# Serve o painel estatico (mesmo origin da API). Montado por ultimo para nao
# mascarar as rotas /api e /ws definidas acima.
_FRONTEND_DIR = os.getenv("FRONTEND_DIR", "/frontend")
if os.path.isdir(_FRONTEND_DIR):
    app.mount("/", StaticFiles(directory=_FRONTEND_DIR, html=True), name="frontend")
