"""API de controle e telemetria do B3 AI Trader."""

import asyncio
import json
import logging
import os
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, Dict, Optional

from fastapi import FastAPI, HTTPException, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles
from redis import asyncio as aioredis

from models import ComandoControle, ConfiguracaoRenkoAtivo, ConfiguracaoRisco, ControleAtivo

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
logger = logging.getLogger("backend_api")

REDIS_URL = os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0")
CHAVE_CONFIG_RISCO = "b3:config:risco"
# Hash ativo -> ultimo payload de telemetria, para o painel abrir com estado.
CHAVE_ESTADO_TELEMETRIA = "b3:estado:telemetria"
CHAVE_HISTORICO_VELAS = "b3:historico:velas1m"
CHAVE_ESTADO_IA = "b3:estado:ia"
# Contadores e posicoes abertas do executor em modo simulado.
CHAVE_EXECUTOR_ESTATISTICAS = "b3:executor:simulado"
CHAVE_EXECUTOR_ABERTAS = "b3:executor:abertas"
CHAVE_EXECUTOR_DECISOES = "b3:executor:decisoes"
# Historico por ativo gravado pelo executor (o global so tem as 500 ultimas).
CHAVE_EXECUTOR_DECISOES_ATIVO = "b3:executor:decisoes:ativo:"
# Hash ativo -> PLAY | PAUSE (controle do operador por ativo).
CHAVE_CONTROLE_ATIVOS = "b3:controle:ativos"
# Hash ativo -> tamanho do bloco Renko em unidade de preco.
CHAVE_CONFIG_RENKO = "b3:config:renko"
# Posicoes reais do MT5 publicadas pelo executor (host).
CHAVE_MT5_POSICOES = "b3:mt5:posicoes"
# Estado do scalper Renko (posicao de giro) publicado pelo executor.
CHAVE_EXECUTOR_GIRO = "b3:executor:giro"
CANAL_COMANDOS = os.getenv("REDIS_CANAL_COMANDOS", "b3:canal:comandos")
CANAL_TELEMETRIA = os.getenv("REDIS_CANAL_TELEMETRIA", "b3:canal:telemetria")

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


async def _ler_mt5_posicoes(redis: aioredis.Redis) -> Optional[dict]:
    """Ultimo retrato das posicoes reais do MT5 (None se ausente)."""
    try:
        bruto = await redis.get(CHAVE_MT5_POSICOES)
    except Exception:
        bruto = None
    dados = _decodificar(bruto) if bruto else None
    return dados if isinstance(dados, dict) else None


async def _ler_giro(redis: aioredis.Redis) -> Optional[dict]:
    """Estado do scalper Renko (giro) publicado pelo executor."""
    try:
        bruto = await redis.get(CHAVE_EXECUTOR_GIRO)
    except Exception:
        bruto = None
    dados = _decodificar(bruto) if bruto else None
    return dados if isinstance(dados, dict) else None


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


_CACHE_VELAS1M: Dict[str, list] = {}
_ULTIMA_PERSISTENCIA_VELAS: Dict[str, float] = {}
_TAREFAS_PERSISTENCIA: set = set()
_OFFSET_MT5_S: Optional[int] = None
INTERVALO_PERSISTENCIA_VELAS_S = 15.0


def _mascarar_url(url: str) -> str:
    """Oculta senha em URLs do tipo rediss://user:senha@host:port."""
    if "://" not in url or "@" not in url:
        return url
    esq, dir_ = url.split("@", 1)
    esquema, cred = esq.split("://", 1)
    if ":" in cred:
        usuario = cred.split(":", 1)[0]
        return f"{esquema}://{usuario}:***@{dir_}"
    return f"{esquema}://***@{dir_}"


def _estimar_offset_mt5(ts_unix: Optional[Any]) -> int:
    """Estima o fuso do servidor MT5 em relacao ao UTC (multiplos de 15 min)."""
    global _OFFSET_MT5_S
    try:
        ts_val = int(ts_unix or 0)
    except (TypeError, ValueError):
        ts_val = 0
    if ts_val > 1_500_000_000:
        diff = ts_val - int(time.time())
        if abs(diff) <= 14 * 3600:
            _OFFSET_MT5_S = int(round(diff / 900.0) * 900)
    return _OFFSET_MT5_S or 0


def _normalizar_barra_utc(barra: Any, offset_s: int) -> Optional[dict]:
    if not isinstance(barra, dict) or not isinstance(barra.get("t"), (int, float)):
        return None
    t = int(barra["t"])
    agora = int(time.time())
    if offset_s and t > agora + 120:
        t -= offset_s
    elif t > agora + 120:
        # Fallback caso o offset ainda nao tenha sido medido
        t -= int(round((t - agora) / 900.0) * 900)
    return {
        "t": t,
        "o": barra.get("o"),
        "h": barra.get("h"),
        "l": barra.get("l"),
        "c": barra.get("c"),
    }


def _carregar_velas_mt5_sync(ativos: list[str], quantidade: int = 300) -> Dict[str, list]:
    """Carrega historico inicial de velas M1 direto do MT5 (somente leitura)."""
    resultado: Dict[str, list] = {}
    try:
        import MetaTrader5 as mt5
    except ImportError:
        return resultado
    mt5_path = os.getenv("MT5_TERMINAL_PATH", "").strip()
    ok_init = mt5.initialize(path=mt5_path) if mt5_path else mt5.initialize()
    if not ok_init:
        return resultado
    try:
        agora = int(time.time())
        offset_s = 0
        for simbolo in ativos:
            tick = mt5.symbol_info_tick(simbolo)
            if tick and getattr(tick, "time", 0) > 1_500_000_000:
                diff = int(tick.time) - agora
                if abs(diff) <= 14 * 3600:
                    offset_s = int(round(diff / 900.0) * 900)
                    break
        if offset_s:
            global _OFFSET_MT5_S
            _OFFSET_MT5_S = offset_s
        for simbolo in ativos:
            rates = mt5.copy_rates_from_pos(simbolo, mt5.TIMEFRAME_M1, 0, quantidade)
            if rates is None or len(rates) == 0:
                continue
            velas = []
            for r in rates:
                t_utc = int(r["time"]) - offset_s
                velas.append({
                    "t": t_utc,
                    "o": float(r["open"]),
                    "h": float(r["high"]),
                    "l": float(r["low"]),
                    "c": float(r["close"]),
                })
            if velas:
                resultado[simbolo] = velas
    except Exception as exc:
        logger.warning("seed M1 do MT5 falhou: %s", exc)
    finally:
        try:
            mt5.shutdown()
        except Exception:
            pass
    return resultado


async def _seed_velas_iniciais(redis: aioredis.Redis) -> None:
    """Popula o cache/Redis com ate 300 velas M1 reais do MT5 no startup."""
    try:
        ativos_set = set((await redis.hgetall(CHAVE_ESTADO_TELEMETRIA)).keys())
        cfg_bruto = await redis.get(CHAVE_CONFIG_RISCO)
        if cfg_bruto:
            cfg = _decodificar(cfg_bruto) or {}
            for a in cfg.get("ativos") or []:
                ativos_set.add(str(a).strip().upper())
        ativos = sorted(a for a in ativos_set if a)
        if not ativos:
            return
        lote = await asyncio.to_thread(_carregar_velas_mt5_sync, ativos, 300)
        if not lote:
            return
        pipe = redis.pipeline()
        for ativo, velas in lote.items():
            _CACHE_VELAS1M[ativo] = velas[-2000:]
            _ULTIMA_PERSISTENCIA_VELAS[ativo] = time.monotonic()
            pipe.set(f"{CHAVE_HISTORICO_VELAS}:{ativo}", json.dumps(_CACHE_VELAS1M[ativo]))
        await pipe.execute()
        logger.info("Seed M1 carregado do MT5 para %d ativo(s) (ate 300 velas cada)", len(lote))
    except Exception as exc:
        logger.warning("nao consegui fazer seed M1 inicial: %s", exc)


async def _ler_historico_velas(redis: aioredis.Redis, ativo: str) -> list:
    if ativo in _CACHE_VELAS1M:
        return _CACHE_VELAS1M[ativo]
    chave = f"{CHAVE_HISTORICO_VELAS}:{ativo}"
    try:
        bruto = await redis.get(chave)
    except Exception:
        return []
    dados = _decodificar(bruto) if bruto else None
    agora = int(time.time())
    historico = [
        v for v in (dados if isinstance(dados, list) else [])
        if isinstance(v, dict) and isinstance(v.get("t"), (int, float)) and int(v["t"]) <= agora + 120
    ]
    _CACHE_VELAS1M[ativo] = historico
    return historico


async def _persistir_historico_velas(redis: aioredis.Redis, ativo: str, serializado: str) -> None:
    chave = f"{CHAVE_HISTORICO_VELAS}:{ativo}"
    try:
        await redis.set(chave, serializado)
    except Exception as exc:
        logger.warning("falha ao salvar historico de velas %s: %s", ativo, exc)


async def _atualizar_historico_velas(
    redis: aioredis.Redis, ativo: str, bar1m, bar1m_prev, offset_s: int = 0
) -> list:
    """Acumula velas de 1m por ativo em memoria (UTC) e persiste no Redis em background."""
    historico = list(await _ler_historico_velas(redis, ativo))
    agora_ts = int(time.time())
    por_tempo = {
        int(v.get("t")): v
        for v in historico
        if isinstance(v, dict) and isinstance(v.get("t"), (int, float)) and int(v.get("t")) <= agora_ts + 120
    }
    mudou = False
    novo_minuto = False
    for barra in (bar1m_prev, bar1m):
        nova = _normalizar_barra_utc(barra, offset_s)
        if nova is not None:
            t = nova["t"]
            atual = por_tempo.get(t)
            if atual is None:
                por_tempo[t] = nova
                mudou = True
                novo_minuto = True
            elif atual != nova:
                por_tempo[t] = nova
                mudou = True

    if mudou:
        historico = sorted(por_tempo.values(), key=lambda v: v.get("t", 0))
        if len(historico) > 2000:
            historico = historico[-2000:]
        _CACHE_VELAS1M[ativo] = historico

        agora = time.monotonic()
        ultima = _ULTIMA_PERSISTENCIA_VELAS.get(ativo, 0.0)
        if novo_minuto or (agora - ultima >= INTERVALO_PERSISTENCIA_VELAS_S):
            _ULTIMA_PERSISTENCIA_VELAS[ativo] = agora
            tarefa = asyncio.create_task(_persistir_historico_velas(redis, ativo, json.dumps(historico)))
            _TAREFAS_PERSISTENCIA.add(tarefa)
            tarefa.add_done_callback(_TAREFAS_PERSISTENCIA.discard)
    return historico


async def _ler_auxiliares_lote(redis: aioredis.Redis) -> tuple:
    """Le IA, executor, MT5 e giro em uma unica ida (pipeline) ao Redis."""
    try:
        pipe = redis.pipeline()
        pipe.get(CHAVE_ESTADO_IA)
        pipe.hgetall(CHAVE_EXECUTOR_ESTATISTICAS)
        pipe.hlen(CHAVE_EXECUTOR_ABERTAS)
        pipe.get(CHAVE_MT5_POSICOES)
        pipe.get(CHAVE_EXECUTOR_GIRO)
        bruto_ia, bruto_exec, abertas_exec, bruto_mt5, bruto_giro = await pipe.execute()
    except Exception as exc:
        logger.warning("falha ao ler auxiliares no Redis: %s", exc)
        return None, None, None, None

    ia = _decodificar(bruto_ia) if bruto_ia else None
    ia = ia if isinstance(ia, dict) else None

    executor = None
    if bruto_exec:
        acertos = _numero(bruto_exec.get("acertos"))
        erros = _numero(bruto_exec.get("erros"))
        decididas = acertos + erros
        executor = {
            "entradas": int(_numero(bruto_exec.get("entradas"))),
            "acertos": int(acertos),
            "erros": int(erros),
            "expirados": int(_numero(bruto_exec.get("expirados"))),
            "abertas": int(abertas_exec or 0),
            "taxa_acerto_pct": round(acertos / decididas * 100.0, 2) if decididas else 0.0,
            "pnl_bps_total": round(_numero(bruto_exec.get("pnl_bps_total")), 2),
            "pnl_bps_medio": round(_numero(bruto_exec.get("pnl_bps_medio")), 2),
            "atualizado_em": bruto_exec.get("atualizado_em"),
        }

    mt5 = _decodificar(bruto_mt5) if bruto_mt5 else None
    mt5 = mt5 if isinstance(mt5, dict) else None

    giro = _decodificar(bruto_giro) if bruto_giro else None
    giro = giro if isinstance(giro, dict) else None
    return ia, executor, mt5, giro


async def _gerar_alertas(redis: aioredis.Redis) -> list:
    """Gera alertas de diagnostico para o operador (sem CLI)."""
    alertas = []
    try:
        config_bruto = await redis.get(CHAVE_CONFIG_RISCO)
        configuracao = json.loads(config_bruto) if config_bruto else {}
    except Exception:
        configuracao = {}

    try:
        controle_bruto = await redis.hgetall(CHAVE_CONTROLE_ATIVOS)
    except Exception:
        controle_bruto = {}
    pausados = {k.upper(): str(v).upper() for k, v in controle_bruto.items()
                if str(v).strip().upper() == "PAUSE"}

    try:
        giro_bruto = await redis.get(CHAVE_EXECUTOR_GIRO)
        giro_dados = json.loads(giro_bruto) if giro_bruto else None
        giro_ativo = bool(giro_dados.get("ativo", False)) if isinstance(giro_dados, dict) else False
    except Exception:
        giro_ativo = False

    try:
        abertas_bruto = await redis.hgetall(CHAVE_EXECUTOR_ABERTAS)
        n_abertas = len(abertas_bruto)
    except Exception:
        n_abertas = 0

    try:
        stats_bruto = await redis.hgetall(CHAVE_EXECUTOR_ESTATISTICAS)
        acertos = _numero(stats_bruto.get("acertos"))
        erros = _numero(stats_bruto.get("erros"))
        expirados = _numero(stats_bruto.get("expirados"))
    except Exception:
        acertos = erros = expirados = 0.0

    try:
        mt5_bruto = await redis.get(CHAVE_MT5_POSICOES)
        mt5_pos = json.loads(mt5_bruto) if mt5_bruto else {}
    except Exception:
        mt5_pos = {}

    # Verificar se executor parece estar rodando
    try:
        decisoes = await redis.lrange(CHAVE_EXECUTOR_DECISOES, -1, -1)
        if not decisoes:
            alertas.append({"tipo": "ALERT", "mensagem": "Nenhuma decisao registrada. O executor pode estar parado."})
    except Exception:
        pass

    # Stop financeiro
    stop_usd = float(configuracao.get("stop_financeiro_usd") or 0)
    if stop_usd > 0 and n_abertas > 0:
        for pos in mt5_pos.get("posicoes", []):
            ativo = pos.get("ativo", "?")
            lucro_usd = float(pos.get("lucro_usd", 0) or 0)
            if abs(lucro_usd) >= stop_usd:
                alertas.append({
                    "tipo": "ALERT",
                    "mensagem": f"Posicao {ativo} atingiu stop financeiro USD {lucro_usd:.2f} (limite {stop_usd:.2f}).",
                    "ativo": ativo,
                })

    # Ativos pausados
    if pausados:
        ativos_pau = ", ".join(sorted(pausados.keys()))
        alertas.append({"tipo": "ALERT", "mensagem": f"Ativos pausados pelo operador: {ativos_pau}."})

    # Giro Renko ativo
    if giro_ativo:
        alertas.append({"tipo": "INFO", "mensagem": "Giro Renko interno ativo. Ordens limit por bloco independentes da entrada principal."})

    # Nenhuma posicao aberta
    if n_abertas == 0:
        alertas.append({"tipo": "INFO", "mensagem": "Nenhuma posicao aberta no momento."})

    # Taxa de acerto
    if acertos + erros + expirados > 0:
        taxa = acertos / (acertos + erros + expirados) * 100.0
        alertas.append({"tipo": "STAT", "mensagem": f"Taxa de acerto {taxa:.1f}% ({int(acertos)} acertos / {int(acertos+erros+expirados)} encerradas)."})

    # Ativos autorizados
    ativos_autorizados = configuracao.get("ativos") or []
    if not ativos_autorizados:
        alertas.append({"tipo": "ALERT", "mensagem": "Lista de ativos autorizados vazia na configuracao."})

    # Conta demo
    conta_demo = os.getenv("EXECUTOR_CONTA_DEMO", "").strip()
    if not conta_demo:
        alertas.append({"tipo": "ALERT", "mensagem": "EXECUTOR_CONTA_DEMO nao definido. Ordens reais podem ser bloqueadas."})

    return alertas


async def _montar_snapshot(redis: aioredis.Redis) -> dict:
    """Estado atual para o cliente que acabou de conectar (ou recarregou)."""
    telemetria: Dict[str, dict] = {}
    for ativo, bruto in (await redis.hgetall(CHAVE_ESTADO_TELEMETRIA)).items():
        payload = _decodificar(bruto)
        if isinstance(payload, dict):
            payload = dict(payload)
            payload["velas1m"] = await _ler_historico_velas(redis, str(ativo).strip().upper())
            telemetria[ativo] = payload
    return {
        "tipo": "snapshot",
        "telemetria": telemetria,
        "ia": await _ler_estado_ia(redis),
        "executor": await _ler_executor(redis),
        "mt5_posicoes": await _ler_mt5_posicoes(redis),
        "giro": await _ler_giro(redis),
    }


@asynccontextmanager
async def lifespan(app: FastAPI):
    global redis_client
    redis_client = aioredis.from_url(REDIS_URL, decode_responses=True)
    try:
        await redis_client.ping()
        logger.info("Conectado ao Redis em %s", _mascarar_url(REDIS_URL))
        tarefa_seed = asyncio.create_task(_seed_velas_iniciais(redis_client))
        _TAREFAS_PERSISTENCIA.add(tarefa_seed)
        tarefa_seed.add_done_callback(_TAREFAS_PERSISTENCIA.discard)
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

    try:
        controles = await redis.hgetall(CHAVE_CONTROLE_ATIVOS)
    except Exception:
        controles = {}

    renko_blocos: Dict[str, float] = {}
    try:
        for k, v in (await redis.hgetall(CHAVE_CONFIG_RENKO)).items():
            try:
                fv = float(v)
                if fv > 0:
                    renko_blocos[str(k).strip().upper()] = fv
            except (TypeError, ValueError):
                pass
    except Exception:
        renko_blocos = {}

    return {
        "status": "ok",
        "redis": "conectado",
        "servico": "backend_api",
        "configuracao_risco": configuracao,
        "controle_ativos": controles,
        "renko_blocos": renko_blocos,
    }


@app.post("/api/configuracao/renko")
async def salvar_bloco_renko(corpo: ConfiguracaoRenkoAtivo) -> dict:
    """Persiste o tamanho individual do bloco Renko de um ativo no Redis."""
    redis = get_redis()
    ativo = corpo.ativo
    brick = float(corpo.brick_size)
    try:
        await redis.hset(CHAVE_CONFIG_RENKO, ativo, str(brick))
        bruto = await redis.hgetall(CHAVE_CONFIG_RENKO)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Falha ao salvar bloco Renko no Redis: {exc}") from exc

    renko_blocos: Dict[str, float] = {}
    for k, v in bruto.items():
        try:
            fv = float(v)
            if fv > 0:
                renko_blocos[str(k).strip().upper()] = fv
        except (TypeError, ValueError):
            pass

    logger.info("bloco Renko atualizado ativo=%s brick_size=%s", ativo, brick)
    return {
        "status": "salvo",
        "ativo": ativo,
        "brick_size": brick,
        "renko_blocos": renko_blocos,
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


@app.post("/api/controle/ativo")
async def controlar_ativo(corpo: ControleAtivo) -> dict:
    """Play, pause ou zerar um ativo especifico (operador)."""
    redis = get_redis()
    ativo = corpo.ativo
    acao = corpo.acao
    estado = None
    if acao in ("play", "pause"):
        estado = "PLAY" if acao == "play" else "PAUSE"
        comando = ComandoControle(acao="CONTROLE_ATIVO", ativo=ativo, controle=estado)
        try:
            await redis.hset(CHAVE_CONTROLE_ATIVOS, ativo, estado)
            assinantes = await redis.publish(CANAL_COMANDOS, comando.model_dump_json())
        except Exception as exc:
            raise HTTPException(status_code=503, detail=f"Falha ao falar com o Redis: {exc}") from exc
        logger.info("controle manual ativo=%s estado=%s assinantes=%s", ativo, estado, assinantes)
    else:
        comando = ComandoControle(acao="ZERAR_ATIVO", ativo=ativo)
        try:
            assinantes = await redis.publish(CANAL_COMANDOS, comando.model_dump_json())
        except Exception as exc:
            raise HTTPException(status_code=503, detail=f"Falha ao falar com o Redis: {exc}") from exc
        logger.warning("zerar manual ativo=%s assinantes=%s", ativo, assinantes)
    return {
        "status": "ok",
        "ativo": ativo,
        "acao": acao,
        "controle": estado,
        "assinantes_notificados": assinantes,
    }


@app.get("/api/controle/ativos")
async def obter_controle_ativos() -> dict:
    """Estado atual (PLAY/PAUSE) por ativo."""
    redis = get_redis()
    try:
        controles = await redis.hgetall(CHAVE_CONTROLE_ATIVOS)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Falha ao falar com o Redis: {exc}") from exc
    return {"controle_ativos": controles}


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


@app.post("/api/controle/executor/restart")
async def reiniciar_executor() -> dict:
    """Solicita ao executor que re-leia a configuracao e reinicialize."""
    redis = get_redis()
    comando = ComandoControle(acao="REINICIAR_EXECUTOR")

    try:
        assinantes = await redis.publish(CANAL_COMANDOS, comando.model_dump_json())
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Falha ao falar com o Redis: {exc}") from exc

    logger.info("Comando de restart publicado em %s", CANAL_COMANDOS)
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
        "mt5_posicoes": await _ler_mt5_posicoes(redis),
                "giro": await _ler_giro(redis),
        "servidor_em": datetime.now(timezone.utc).isoformat(),
    }


@app.get("/api/alertas")
async def obter_alertas() -> dict:
    """Alertas de diagnostico para o operador (sem CLI)."""
    redis = get_redis()
    try:
        alertas = await _gerar_alertas(redis)
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Falha ao gerar alertas: {exc}") from exc
    return {
        "alertas": alertas,
        "gerado_em": datetime.now(timezone.utc).isoformat(),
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
    ultimo_mt5: Optional[str] = None
    ultimo_giro: Optional[str] = None
    ultima_checagem = 0.0

    try:
        # Sem isto o painel fica vazio ate o proximo tick (ou para sempre, se
        # o EA estiver parado). O snapshot tambem carrega a IA ja publicada.
        snapshot = await _montar_snapshot(redis)
        ultima_ia = json.dumps(snapshot["ia"], sort_keys=True)
        ultimo_executor = json.dumps(snapshot["executor"], sort_keys=True)
        ultimo_mt5 = json.dumps(snapshot.get("mt5_posicoes"), sort_keys=True)
        ultimo_giro = json.dumps(snapshot.get("giro"), sort_keys=True)
        if snapshot["telemetria"] or snapshot["ia"] is not None or snapshot["executor"]:
            await websocket.send_text(json.dumps(snapshot))

        while True:
            mensagem = await pubsub.get_message(ignore_subscribe_messages=True, timeout=0.5)
            processadas = 0
            while mensagem is not None and processadas < 50:
                if mensagem["type"] == "message":
                    dados = mensagem["data"]
                    payload = _decodificar(dados)
                    if isinstance(payload, dict) and payload.get("ativo"):
                        payload["recebido_em"] = datetime.now(timezone.utc).isoformat()
                        ativo_norm = str(payload["ativo"]).strip().upper()
                        offset_s = _estimar_offset_mt5(payload.get("ts_unix"))
                        bar1m_utc = _normalizar_barra_utc(payload.get("bar1m"), offset_s)
                        bar1m_prev_utc = _normalizar_barra_utc(payload.get("bar1m_prev"), offset_s)
                        if bar1m_utc is not None:
                            payload["bar1m"] = bar1m_utc
                        if bar1m_prev_utc is not None:
                            payload["bar1m_prev"] = bar1m_prev_utc
                        await _atualizar_historico_velas(
                            redis, ativo_norm, bar1m_utc, bar1m_prev_utc, offset_s=0
                        )
                        dados = json.dumps(payload)
                    await websocket.send_text(dados)
                    processadas += 1
                mensagem = await pubsub.get_message(ignore_subscribe_messages=True, timeout=0.0)

            # IA/executor/MT5/giro: 1 unica ida (pipeline) a cada 2 s para nao
            # bloquear o streaming de telemetria com Redis remoto (Upstash).
            agora = time.monotonic()
            if agora - ultima_checagem >= 2.0:
                ultima_checagem = agora
                ia, executor, mt5_pos, giro = await _ler_auxiliares_lote(redis)

                ia_serializada = json.dumps(ia, sort_keys=True)
                if ia_serializada != ultima_ia:
                    ultima_ia = ia_serializada
                    await websocket.send_text(json.dumps({"tipo": "ia", "ia": ia}))

                executor_serializado = json.dumps(executor, sort_keys=True)
                if executor_serializado != ultimo_executor:
                    ultimo_executor = executor_serializado
                    await websocket.send_text(
                        json.dumps({"tipo": "executor", "executor": executor})
                    )

                mt5_serializado = json.dumps(mt5_pos, sort_keys=True)
                if mt5_serializado != ultimo_mt5:
                    ultimo_mt5 = mt5_serializado
                    await websocket.send_text(
                        json.dumps({"tipo": "mt5", "mt5_posicoes": mt5_pos})
                    )

                giro_serializado = json.dumps(giro, sort_keys=True)
                if giro_serializado != ultimo_giro:
                    ultimo_giro = giro_serializado
                    await websocket.send_text(
                        json.dumps({"tipo": "giro", "giro": giro})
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
# Fallback para execucao local no Windows
if not os.path.isdir(_FRONTEND_DIR):
    _FRONTEND_DIR = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "frontend_web")
if os.path.isdir(_FRONTEND_DIR):
    _INDEX_HTML = os.path.join(_FRONTEND_DIR, "index.html")

    @app.get("/forex", include_in_schema=False)
    @app.get("/b3", include_in_schema=False)
    async def painel_mercado():
        return FileResponse(_INDEX_HTML)

    app.mount("/", StaticFiles(directory=_FRONTEND_DIR, html=True), name="frontend")
