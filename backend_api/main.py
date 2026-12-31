"""API de controle e telemetria do B3 AI Trader."""

import asyncio
import glob
import json
import logging
import os
import secrets
import time
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

from fastapi import Body, FastAPI, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles
from models import (
    ATIVOS_MONITORADOS,
    ComandoControle,
    ConfiguracaoRenkoAtivo,
    ConfiguracaoRisco,
    ControleAtivo,
    SegurancaUSDAtivo,
)
from redis import asyncio as aioredis

try:
    from otimizador_renko import otimizar_renko
except ImportError:
    from backend_api.otimizador_renko import otimizar_renko

try:
    from laboratorio import obter_dados_laboratorio
    from otimizador_parciais import (
        aplicar_parciais_no_redis,
        contar_caminhos_disponiveis,
        ler_cache_otimizacao_parciais,
        otimizar_parciais_laboratorio,
    )
except ImportError:
    from backend_api.laboratorio import obter_dados_laboratorio
    from backend_api.otimizador_parciais import (
        aplicar_parciais_no_redis,
        contar_caminhos_disponiveis,
        ler_cache_otimizacao_parciais,
        otimizar_parciais_laboratorio,
    )

try:
    from seguranca_usd import PADRAO_SEGURANCA_USD as _SEG_PADRAO_CORE
    from seguranca_usd import normalizar_parametros as _normalizar_seg_core
    from seguranca_usd import padrao_para_ativo as _padrao_seg_ativo_core
except ImportError:
    try:
        from core_engine.seguranca_usd import PADRAO_SEGURANCA_USD as _SEG_PADRAO_CORE
        from core_engine.seguranca_usd import normalizar_parametros as _normalizar_seg_core
        from core_engine.seguranca_usd import padrao_para_ativo as _padrao_seg_ativo_core
    except ImportError:
        import sys as _sys
        _raiz_core = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "core_engine")
        if _raiz_core not in _sys.path:
            _sys.path.insert(0, _raiz_core)
        from seguranca_usd import PADRAO_SEGURANCA_USD as _SEG_PADRAO_CORE
        from seguranca_usd import normalizar_parametros as _normalizar_seg_core
        from seguranca_usd import padrao_para_ativo as _padrao_seg_ativo_core

try:
    from rolagem_b3 import (
        aplicar_rolagem_b3_redis_async,
        atualizar_env_b3,
        dias_antes_rolagem,
        resolver_ativos_b3,
        rolagem_automatica_ativa,
    )
except ImportError:
    from core_engine.rolagem_b3 import (
        aplicar_rolagem_b3_redis_async,
        atualizar_env_b3,
        dias_antes_rolagem,
        resolver_ativos_b3,
        rolagem_automatica_ativa,
    )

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
CHAVE_PARCIAIS_MANUAIS = "b3:executor:parciais_manuais"
CHAVE_EXECUTOR_DECISOES = "b3:executor:decisoes"
# Historico por ativo gravado pelo executor (o global so tem as 500 ultimas).
CHAVE_EXECUTOR_DECISOES_ATIVO = "b3:executor:decisoes:ativo:"
# Hash ativo -> PLAY | PAUSE (controle do operador por ativo).
CHAVE_CONTROLE_ATIVOS = "b3:controle:ativos"
# Bloqueio global do panico: existe = bloqueado.
CHAVE_BLOQUEIO_PANICO = "b3:controle:bloqueio"
# Hash ativo -> tamanho do bloco Renko em unidade de preco.
CHAVE_CONFIG_RENKO = "b3:config:renko"
# Hash ativo -> JSON de trailing stop/break-even financeiro por ativo (MACD e Giro Hedge).
CHAVE_CONFIG_SEGURANCA = "b3:config:seguranca"
CHAVE_AUTOCAL_CONFIG = "b3:config:autocalibrador"
CHAVE_AUTOCAL_ESTADO = "b3:estado:autocalibrador"
CHAVE_AUTOCAL_HIST = "b3:autocalibrador:historico"
SEGURANCA_USD_PADRAO = dict(_SEG_PADRAO_CORE)


def _padrao_seguranca_ativo(ativo: Optional[str] = None) -> Dict[str, float]:
    return _padrao_seg_ativo_core(ativo)


def _normalizar_seguranca_usd(item: Any, ativo: Optional[str] = None) -> Dict[str, float]:
    return _normalizar_seg_core(item, ativo=ativo)
# Posicoes reais do MT5 publicadas pelo executor (host).
CHAVE_MT5_POSICOES = "b3:mt5:posicoes"
# Estado do scalper Renko (posicao de giro) publicado pelo executor.
CHAVE_EXECUTOR_GIRO = "b3:executor:giro"
CHAVE_CACHE_OTIMIZACAO = "b3:otimizacao:renko:v2"
CANAL_COMANDOS = os.getenv("REDIS_CANAL_COMANDOS", "b3:canal:comandos")
CANAL_TELEMETRIA = os.getenv("REDIS_CANAL_TELEMETRIA", "b3:canal:telemetria")

redis_client: Optional[aioredis.Redis] = None


def _eh_perfil_b3() -> bool:
    """Identifica se esta instancia da API atende o perfil B3 (BRL) ou Forex (USD)."""
    env_file = (os.getenv("B3_ENV_FILE") or "").strip().lower()
    if env_file.endswith(".env.b3"):
        return True
    if REDIS_URL.rstrip("/").endswith("/1") or "b3xp:" in CANAL_TELEMETRIA.lower():
        return True
    ativos_env = [a.strip().upper() for a in os.getenv("EXECUTOR_ATIVOS", "").split(",") if a.strip()]
    if ativos_env and all(a.startswith(("WIN", "IND", "WDO", "DOL", "BIT")) for a in ativos_env):
        return True
    return False


def _moeda_perfil() -> str:
    return "BRL" if _eh_perfil_b3() else "USD"


def _ativos_padrao_perfil() -> List[str]:
    """Ativos padrao do perfil ativo (B3: EXECUTOR_ATIVOS do .env.b3)."""
    env = _ler_env_perfil()
    brutos = env.get("EXECUTOR_ATIVOS") or ""
    ativos = [a.strip().upper() for a in str(brutos).split(",") if a.strip()]
    if _eh_perfil_b3() and ativos and rolagem_automatica_ativa():
        ativos, _ = resolver_ativos_b3(ativos, dias_antes=dias_antes_rolagem())
    if not ativos and not _eh_perfil_b3():
        ativos = list(ATIVOS_MONITORADOS)
    return ativos


def _simbolo_moeda(moeda: Optional[str] = None) -> str:
    m = (moeda or _moeda_perfil()).strip().upper()
    return "R$" if m == "BRL" else "US$"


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
    if offset_s:
        # Aplica -offset_s quando aproxima a barra do UTC atual (suporta fusos + e - sem dupla conversao)
        if abs((t - offset_s) - agora) < abs(t - agora) - 60:
            t -= offset_s
    elif abs(t - agora) > 600 and abs(t - agora) <= 14 * 3600:
        # Fallback caso o offset ainda nao tenha sido medido (positivo ou negativo, multiplos de 15 min)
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
        pipe.hgetall(CHAVE_EXECUTOR_ABERTAS)
        pipe.get(CHAVE_MT5_POSICOES)
        pipe.get(CHAVE_EXECUTOR_GIRO)
        pipe.get(CHAVE_PARCIAIS_MANUAIS)
        bruto_ia, bruto_exec, abertas_raw, bruto_mt5, bruto_giro, bruto_parciais_man = await pipe.execute()
    except Exception as exc:
        logger.warning("falha ao ler auxiliares no Redis: %s", exc)
        return None, None, None, None

    ia = _decodificar(bruto_ia) if bruto_ia else None
    ia = ia if isinstance(ia, dict) else None

    abertas_detalhe = {}
    if isinstance(abertas_raw, dict):
        for k_ab, v_ab in abertas_raw.items():
            dec_ab = _decodificar(v_ab)
            if isinstance(dec_ab, dict):
                abertas_detalhe[str(k_ab).strip().upper()] = dec_ab

    parciais_manuais = _decodificar(bruto_parciais_man) if bruto_parciais_man else {}
    if not isinstance(parciais_manuais, dict):
        parciais_manuais = {}

    executor = None
    if bruto_exec or abertas_detalhe or parciais_manuais:
        acertos = _numero((bruto_exec or {}).get("acertos"))
        erros = _numero((bruto_exec or {}).get("erros"))
        decididas = acertos + erros
        executor = {
            "entradas": int(_numero((bruto_exec or {}).get("entradas"))),
            "acertos": int(acertos),
            "erros": int(erros),
            "expirados": int(_numero((bruto_exec or {}).get("expirados"))),
            "abertas": len(abertas_detalhe),
            "abertas_detalhe": abertas_detalhe,
            "parciais_manuais": parciais_manuais,
            "taxa_acerto_pct": round(acertos / decididas * 100.0, 2) if decididas else 0.0,
            "pnl_bps_total": round(_numero((bruto_exec or {}).get("pnl_bps_total")), 2),
            "pnl_bps_medio": round(_numero((bruto_exec or {}).get("pnl_bps_medio")), 2),
            "atualizado_em": (bruto_exec or {}).get("atualizado_em"),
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
    moeda_alerta = str(mt5_pos.get("moeda") or _moeda_perfil()).strip().upper()
    simb_alerta = _simbolo_moeda(moeda_alerta)
    if stop_usd > 0 and n_abertas > 0:
        for pos in mt5_pos.get("posicoes", []):
            ativo = pos.get("ativo", "?")
            lucro_usd = float(pos.get("lucro_usd", 0) or 0)
            if abs(lucro_usd) >= stop_usd:
                alertas.append({
                    "tipo": "ALERT",
                    "mensagem": f"Posicao {ativo} atingiu stop financeiro {simb_alerta} {lucro_usd:.2f} (limite {simb_alerta} {stop_usd:.2f}).",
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


_LAB_AUTOCAL_ESTADO: Dict[str, Any] = {
    "ativo": os.getenv("LAB_AUTOCAL_ATIVO", "1").strip().lower() not in {"0", "false", "nao", "off"},
    "intervalo_s": max(300, int(float(os.getenv("LAB_AUTOCAL_INTERVALO_S", "1800") or 1800))),
    "min_novos": max(1, int(float(os.getenv("LAB_AUTOCAL_MIN_NOVOS", "8") or 8))),
    "janela_recente": max(10, int(float(os.getenv("LAB_AUTOCAL_JANELA", "50") or 50))),
    "ultima_execucao_em": None,
    "ultimo_total_caminhos": 0,
    "total_caminhos_atual": 0,
    "rodadas": 0,
    "ultimo_resultado": None,
}


async def _loop_autocal_laboratorio(redis: aioredis.Redis) -> None:
    """Recalibra automaticamente parciais e giros do Laboratorio por tempo + novas medicoes."""
    if not _LAB_AUTOCAL_ESTADO["ativo"]:
        return
    intervalo_s = _LAB_AUTOCAL_ESTADO["intervalo_s"]
    min_novos = _LAB_AUTOCAL_ESTADO["min_novos"]
    janela = _LAB_AUTOCAL_ESTADO["janela_recente"]
    ultimo_ts = 0.0
    ultimo_total = await asyncio.to_thread(contar_caminhos_disponiveis)
    _LAB_AUTOCAL_ESTADO["ultimo_total_caminhos"] = ultimo_total
    _LAB_AUTOCAL_ESTADO["total_caminhos_atual"] = ultimo_total
    log_path = os.path.join(
        os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
        "dados",
        "lab_autocal_log.jsonl",
    )

    while True:
        try:
            await asyncio.sleep(min(300, intervalo_s))
            agora_mono = asyncio.get_running_loop().time()
            total_atual = await asyncio.to_thread(contar_caminhos_disponiveis)
            _LAB_AUTOCAL_ESTADO["total_caminhos_atual"] = total_atual
            novos = total_atual - ultimo_total
            if (agora_mono - ultimo_ts) < intervalo_s or novos < min_novos:
                continue

            resultado = await asyncio.to_thread(
                otimizar_parciais_laboratorio,
                janela_recente=janela,
            )
            res_apl = await aplicar_parciais_no_redis(
                redis,
                resultado,
                chave_seguranca=CHAVE_CONFIG_SEGURANCA,
            )
            ultimo_ts = agora_mono
            ultimo_total = total_atual
            _LAB_AUTOCAL_ESTADO["ultima_execucao_em"] = resultado.get("gerado_em")
            _LAB_AUTOCAL_ESTADO["ultimo_total_caminhos"] = total_atual
            _LAB_AUTOCAL_ESTADO["rodadas"] = int(_LAB_AUTOCAL_ESTADO["rodadas"]) + 1
            _LAB_AUTOCAL_ESTADO["ultimo_resultado"] = {
                "novos_caminhos": novos,
                "aplicados": res_apl.get("aplicados", []),
                "total": res_apl.get("total", 0),
            }
            logger.info(
                "Lab Auto-Calibracao executada: +%d novos caminhos, %d ativos aplicados",
                novos,
                int(res_apl.get("total") or 0),
            )
            try:
                os.makedirs(os.path.dirname(log_path), exist_ok=True)
                with open(log_path, "a", encoding="utf-8") as f:
                    f.write(
                        json.dumps(
                            {
                                "em": resultado.get("gerado_em"),
                                "novos_caminhos": novos,
                                "total_caminhos": total_atual,
                                "janela_recente": janela,
                                "aplicados": res_apl.get("aplicados", []),
                            },
                            ensure_ascii=False,
                        )
                        + "\n"
                    )
            except Exception:
                pass
        except asyncio.CancelledError:
            break
        except Exception as exc:
            logger.warning("Erro no agendador automatico do Laboratorio: %s", exc)


@asynccontextmanager
async def lifespan(app: FastAPI):
    global redis_client
    redis_client = aioredis.from_url(REDIS_URL, decode_responses=True)
    tarefa_lab_autocal = None
    try:
        await redis_client.ping()
        logger.info("Conectado ao Redis em %s", _mascarar_url(REDIS_URL))
        if _eh_perfil_b3() and rolagem_automatica_ativa():
            dias_rol = dias_antes_rolagem()
            env_b3_arq = os.getenv("B3_ENV_FILE") or ".env.b3"
            trocas_env = await asyncio.to_thread(atualizar_env_b3, env_b3_arq, None, dias_rol)
            trocas_red = await aplicar_rolagem_b3_redis_async(redis_client, None, dias_rol)
            trocas_tot = {**trocas_env, **trocas_red}
            if trocas_tot:
                logger.info("Rolagem automatica B3 (D-%d) aplicada: %s", dias_rol, trocas_tot)
        tarefa_seed = asyncio.create_task(_seed_velas_iniciais(redis_client))
        _TAREFAS_PERSISTENCIA.add(tarefa_seed)
        tarefa_seed.add_done_callback(_TAREFAS_PERSISTENCIA.discard)
        tarefa_lab_autocal = asyncio.create_task(_loop_autocal_laboratorio(redis_client))
    except Exception as exc:  # pragma: no cover - depende do ambiente
        logger.warning("Redis indisponível na inicialização: %s", exc)
    yield
    if tarefa_lab_autocal is not None:
        tarefa_lab_autocal.cancel()
        try:
            await tarefa_lab_autocal
        except asyncio.CancelledError:
            pass
    await redis_client.aclose()
    redis_client = None


app = FastAPI(title="B3 AI Trader - Backend API", version="0.1.0", lifespan=lifespan)

# Origens autorizadas: por padrao so o proprio painel (mesma origem nao precisa
# de CORS). Para liberar outra origem, defina CORS_ORIGINS separado por virgula;
# "*" volta ao comportamento antigo e NAO deve ser usado fora de desenvolvimento.
_CORS_ORIGINS = [o.strip() for o in os.getenv("CORS_ORIGINS", "").split(",") if o.strip()]
app.add_middleware(
    CORSMiddleware,
    allow_origins=_CORS_ORIGINS,
    allow_credentials=False,
    allow_methods=["*"],
    allow_headers=["*"],
)

# Token opcional: quando API_TOKEN esta definido, toda chamada de ESCRITA em
# /api (POST/PUT/PATCH/DELETE) precisa enviar "Authorization: Bearer <token>".
# Sem a variavel, a API continua aberta como antes (uso local).
API_TOKEN = os.getenv("API_TOKEN", "").strip()


@app.middleware("http")
async def _exigir_token(request: Request, call_next):
    if (
        API_TOKEN
        and request.method in {"POST", "PUT", "PATCH", "DELETE"}
        and request.url.path.startswith("/api/")
    ):
        enviado = request.headers.get("authorization", "")
        esperado = f"Bearer {API_TOKEN}"
        # compare_digest evita vazar o token pelo tempo de resposta.
        if not secrets.compare_digest(enviado, esperado):
            return JSONResponse(status_code=401, content={"detail": "Token ausente ou invalido"})
    return await call_next(request)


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

    bloqueado = bool(await redis.get(CHAVE_BLOQUEIO_PANICO))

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
        "mercado": "B3" if _eh_perfil_b3() else "FOREX",
        "moeda": _moeda_perfil(),
        "simbolo_moeda": _simbolo_moeda(),
        "configuracao_risco": configuracao,
        "ativos_padrao": _ativos_padrao_perfil(),
        "controle_ativos": controles,
        "bloqueado": bloqueado,
        "renko_blocos": renko_blocos,
    }


@app.post("/api/configuracao/renko")
async def salvar_bloco_renko(corpo: ConfiguracaoRenkoAtivo) -> dict:
    """Persiste o tamanho individual do bloco Renko de um ativo no Redis."""
    redis = get_redis()
    ativo = corpo.ativo
    brick = float(corpo.brick_size)
    comando = ComandoControle(acao="ATUALIZAR_RENKO", ativo=ativo, brick_size=brick)
    try:
        await redis.hset(CHAVE_CONFIG_RENKO, ativo, str(brick))
        assinantes = await redis.publish(CANAL_COMANDOS, comando.model_dump_json())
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

    logger.info("bloco Renko atualizado ativo=%s brick_size=%s assinantes=%s", ativo, brick, assinantes)
    return {
        "status": "salvo",
        "ativo": ativo,
        "brick_size": brick,
        "assinantes_notificados": assinantes,
        "renko_blocos": renko_blocos,
    }


_CACHE_CAMINHOS_ATIVOS: Dict[str, Any] = {"ts": 0.0, "dados": {}}
_CACHE_CAMINHOS_LOCK = asyncio.Lock()
_CACHE_OTIMIZACAO_LOCK = asyncio.Lock()


def _raiz_projeto() -> str:
    return os.path.abspath(os.path.join(os.path.dirname(__file__), ".."))


def _ler_env_perfil() -> Dict[str, str]:
    """Le parametros nao-sensiveis do .env/.env.b3 do perfil ativo (sempre fresco)."""
    env_map: Dict[str, str] = {}
    env_file = os.getenv("B3_ENV_FILE") or (".env.b3" if _eh_perfil_b3() else ".env")
    caminho = env_file if os.path.isabs(env_file) else os.path.join(_raiz_projeto(), env_file)
    if os.path.exists(caminho):
        try:
            with open(caminho, "r", encoding="utf-8", errors="ignore") as f:
                for linha in f:
                    ln = linha.strip()
                    if not ln or ln.startswith("#") or "=" not in ln:
                        continue
                    k, v = ln.split("=", 1)
                    ku = k.strip()
                    if any(seg in ku.upper() for seg in ("TOKEN", "KEY", "SECRET", "PASS")):
                        continue
                    env_map[ku] = v.strip().strip('"').strip("'")
        except OSError:
            pass
    for k, v in os.environ.items():
        if k not in env_map and not any(seg in k.upper() for seg in ("TOKEN", "KEY", "SECRET", "PASS")):
            env_map[k] = v
    return env_map


def _resumir_caminhos_disco() -> Dict[str, Dict[str, Any]]:
    """Agrega estatisticas dos caminhos gravados por ativo (cache curto de 8s)."""
    agora = time.monotonic()
    if agora - float(_CACHE_CAMINHOS_ATIVOS.get("ts") or 0.0) < 30.0 and _CACHE_CAMINHOS_ATIVOS.get("dados"):
        return _CACHE_CAMINHOS_ATIVOS["dados"]

    sub = "caminhos_b3" if _eh_perfil_b3() else "caminhos"
    pasta = os.path.join(_raiz_projeto(), "dados", sub)
    acum: Dict[str, Dict[str, Any]] = {}
    if os.path.isdir(pasta):
        for arq in glob.glob(os.path.join(pasta, "*.json")):
            try:
                with open(arq, "r", encoding="utf-8") as f:
                    d = json.load(f)
            except Exception:
                continue
            at = str(d.get("ativo") or "").strip().upper()
            if not at or at in ("USDBRL", "HK50"):
                continue
            st = acum.setdefault(at, {
                "total": 0, "executados": 0, "recusados": 0,
                "acertos": 0, "erros": 0, "breakeven": 0,
                "scores": [], "mfes": [], "maes": [], "atrs": [],
            })
            st["total"] += 1
            origem = str(d.get("origem") or "").lower()
            motivo = str(d.get("motivo") or "").lower()
            if origem == "recusado" or d.get("motivo_recusa"):
                st["recusados"] += 1
            else:
                st["executados"] += 1
                if motivo in ("alvo", "trailing", "gain"):
                    st["acertos"] += 1
                elif motivo in ("stop", "loss"):
                    st["erros"] += 1
                elif motivo == "breakeven":
                    st["breakeven"] += 1
            feat = d.get("features") if isinstance(d.get("features"), dict) else {}
            if feat.get("score") is not None:
                try:
                    st["scores"].append(float(feat["score"]))
                except (TypeError, ValueError):
                    pass
            if feat.get("atr_m1_bps") is not None:
                try:
                    av = float(feat["atr_m1_bps"])
                    if av > 0:
                        st["atrs"].append(av)
                except (TypeError, ValueError):
                    pass
            # Calcula MFE/MAE em bps a partir dos pontos se disponivel
            pts = d.get("pontos")
            ent = float(d.get("preco_entrada") or 0.0)
            lado_ef = str(d.get("lado_executado") or d.get("lado") or "").upper()
            if isinstance(pts, list) and pts and ent > 0 and lado_ef in ("COMPRA", "VENDA"):
                s = 1.0 if lado_ef == "COMPRA" else -1.0
                mfe = 0.0
                mae = 0.0
                for pt in pts:
                    px = pt.get("p") if isinstance(pt, dict) else (pt[1] if isinstance(pt, list) and len(pt) >= 2 else None)
                    if px is None:
                        continue
                    try:
                        bps = (float(px) - ent) / ent * 10000.0 * s
                    except (TypeError, ValueError):
                        continue
                    if bps > mfe:
                        mfe = bps
                    if bps < mae:
                        mae = bps
                st["mfes"].append(mfe)
                st["maes"].append(mae)

    saida: Dict[str, Dict[str, Any]] = {}
    for at, st in acum.items():
        decididas = st["acertos"] + st["erros"]
        saida[at] = {
            "total": st["total"],
            "executados": st["executados"],
            "recusados": st["recusados"],
            "acertos": st["acertos"],
            "erros": st["erros"],
            "breakeven": st["breakeven"],
            "wr_pct": round(st["acertos"] / decididas * 100.0, 1) if decididas > 0 else None,
            "score_medio": round(sum(st["scores"]) / len(st["scores"]), 1) if st["scores"] else None,
            "n_com_score": len(st["scores"]),
            "mfe_medio_bps": round(sum(st["mfes"]) / len(st["mfes"]), 1) if st["mfes"] else None,
            "mae_medio_bps": round(sum(st["maes"]) / len(st["maes"]), 1) if st["maes"] else None,
            "atr_medio_bps": round(sum(st["atrs"]) / len(st["atrs"]), 2) if st["atrs"] else None,
        }
    _CACHE_CAMINHOS_ATIVOS["ts"] = time.monotonic()
    _CACHE_CAMINHOS_ATIVOS["dados"] = saida
    return saida


def _resumir_historico_pnl() -> Dict[str, Dict[str, Any]]:
    """Soma o historico multi-dia de PnL real por ativo (dados/historico_pnl_diario*.json)."""
    arq = "historico_pnl_diario_b3.json" if _eh_perfil_b3() else "historico_pnl_diario.json"
    caminho = os.path.join(_raiz_projeto(), "dados", arq)
    if not os.path.exists(caminho):
        return {}
    try:
        with open(caminho, "r", encoding="utf-8") as f:
            bruto = json.load(f)
    except Exception:
        return {}
    if not isinstance(bruto, dict):
        return {}
    acum: Dict[str, Dict[str, Any]] = {}
    for _dia, reg in bruto.items():
        if not isinstance(reg, dict):
            continue
        por_at = reg.get("por_ativo")
        if not isinstance(por_at, dict):
            continue
        for at, v in por_at.items():
            if not isinstance(v, dict):
                continue
            sym = str(at).strip().upper()
            st = acum.setdefault(sym, {"dias": 0, "fechados": 0, "wins": 0, "losses": 0, "realizado": 0.0, "comissao": 0.0})
            st["dias"] += 1
            st["fechados"] += int(v.get("fechados") or 0)
            st["wins"] += int(v.get("wins") or 0)
            st["losses"] += int(v.get("losses") or 0)
            st["realizado"] += float(v.get("realizado") or 0.0)
            st["comissao"] += float(v.get("comissao") or 0.0)
    for st in acum.values():
        st["realizado"] = round(st["realizado"], 2)
        st["comissao"] = round(st["comissao"], 2)
        tot_wl = st["wins"] + st["losses"]
        st["wr_pct"] = round(st["wins"] / tot_wl * 100.0, 1) if tot_wl > 0 else None
    return acum


def _ler_serie_historico_curva(dias: int = 0, ativo: str = "") -> Dict[str, Any]:
    """Retorna serie diaria e acumulada de dados/historico_pnl_diario*.json."""
    eh_b3 = _eh_perfil_b3()
    arq = "historico_pnl_diario_b3.json" if eh_b3 else "historico_pnl_diario.json"
    moeda = "BRL" if eh_b3 else "USD"
    caminho = os.path.join(_raiz_projeto(), "dados", arq)
    if not os.path.exists(caminho):
        return {"ok": True, "moeda": moeda, "ativo": ativo or None, "dias": []}
    try:
        with open(caminho, "r", encoding="utf-8") as f:
            bruto = json.load(f)
    except Exception as exc:
        return {"ok": False, "erro": str(exc), "moeda": moeda, "dias": []}
    if not isinstance(bruto, dict):
        return {"ok": True, "moeda": moeda, "ativo": ativo or None, "dias": []}

    ativos_filtro = {a.strip().upper() for a in str(ativo or "").split(",") if a.strip()}
    datas = sorted(k for k in bruto.keys() if isinstance(bruto.get(k), dict))
    if dias and dias > 0:
        datas = datas[-dias:]

    serie: List[Dict[str, Any]] = []
    acum_real = 0.0
    acum_liq = 0.0
    for dt in datas:
        reg = bruto[dt]
        if ativos_filtro:
            por_at = reg.get("por_ativo") or {}
            real_dia = 0.0
            com_dia = 0.0
            fech_dia = 0
            wins_dia = 0
            losses_dia = 0
            for a_f in ativos_filtro:
                info_a = por_at.get(a_f)
                if isinstance(info_a, dict):
                    real_dia += float(info_a.get("realizado") or 0.0)
                    com_dia += float(info_a.get("comissao") or 0.0)
                    fech_dia += int(info_a.get("fechados") or 0)
                    wins_dia += int(info_a.get("wins") or 0)
                    losses_dia += int(info_a.get("losses") or 0)
            flut_dia = 0.0
            liq_dia = real_dia
        else:
            real_dia = float(reg.get("realizado") or 0.0)
            com_dia = float(reg.get("comissao") or 0.0)
            flut_dia = float(reg.get("flutuante") or 0.0)
            liq_dia = float(reg.get("liquido") if reg.get("liquido") is not None else (real_dia + flut_dia))
            fech_dia = int(reg.get("fechados") or 0)
            wins_dia = int(reg.get("wins") or 0)
            losses_dia = int(reg.get("losses") or 0)

        acum_real += real_dia
        acum_liq = acum_real + flut_dia if not ativos_filtro else acum_real
        serie.append({
            "data": dt,
            "realizado": round(real_dia, 2),
            "comissao": round(com_dia, 2),
            "flutuante": round(flut_dia, 2),
            "liquido_dia": round(liq_dia, 2),
            "acum_realizado": round(acum_real, 2),
            "acum_liquido": round(acum_liq, 2),
            "fechados": fech_dia,
            "wins": wins_dia,
            "losses": losses_dia,
        })

    return {
        "ok": True,
        "moeda": moeda,
        "ativo": ",".join(sorted(ativos_filtro)) if ativos_filtro else None,
        "total_dias": len(serie),
        "dias": serie,
    }


@app.get("/api/mt5/historico_curva")
async def obter_historico_curva(dias: int = 0, ativo: str = "") -> dict:
    """Retorna a curva historica de capital (diaria e acumulada) para a aba Eficiencia."""
    return await asyncio.to_thread(_ler_serie_historico_curva, dias, ativo)


@app.get("/api/configuracao/ativos")
async def obter_configuracao_ativos() -> dict:
    """Retorna calibracao operacional completa e estatisticas reais por ativo (desvinculado do grafico)."""
    redis = get_redis()
    env = _ler_env_perfil()
    eh_b3 = _eh_perfil_b3()
    moeda = _moeda_perfil()
    simbolo_moeda = _simbolo_moeda(moeda)

    try:
        pipe = redis.pipeline()
        pipe.get(CHAVE_CONFIG_RISCO)
        pipe.hgetall(CHAVE_CONTROLE_ATIVOS)
        pipe.hgetall(CHAVE_CONFIG_RENKO)
        pipe.hgetall(CHAVE_ESTADO_TELEMETRIA)
        pipe.get(CHAVE_MT5_POSICOES)
        pipe.get(CHAVE_EXECUTOR_GIRO)
        cfg_raw, controles_raw, renko_raw, tele_raw, mt5_raw, giro_raw = await pipe.execute()
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Falha ao ler configuracao de ativos: {exc}") from exc

    cfg = _decodificar(cfg_raw) or {}
    if not isinstance(cfg, dict):
        cfg = {}
    mt5_dados = _decodificar(mt5_raw) or {}
    if not isinstance(mt5_dados, dict):
        mt5_dados = {}
    giro_dados = _decodificar(giro_raw) or {}
    if not isinstance(giro_dados, dict):
        giro_dados = {}

    renko_robo: Dict[str, float] = {}
    for k, v in (renko_raw or {}).items():
        try:
            fv = float(v)
            if fv > 0:
                renko_robo[str(k).strip().upper()] = fv
        except (TypeError, ValueError):
            pass

    tele_map: Dict[str, Dict[str, Any]] = {}
    for k, v in (tele_raw or {}).items():
        dec = _decodificar(v)
        if isinstance(dec, dict):
            tele_map[str(k).strip().upper()] = dec

    autorizados = {
        str(a).strip().upper()
        for a in (cfg.get("ativos") or ([cfg.get("ativo")] if cfg.get("ativo") else []))
        if str(a).strip()
    }
    giro_permitidos = {
        a.strip().upper()
        for a in (env.get("EXECUTOR_GIRO_ATIVOS") or "").split(",")
        if a.strip()
    }
    ativos_invertidos = {
        a.strip().upper()
        for a in (env.get("EXECUTOR_INVERTER_ATIVOS") or "").split(",")
        if a.strip()
    }
    giro_ativos_map = giro_dados.get("ativos") if isinstance(giro_dados.get("ativos"), dict) else {}
    parametros_ativos = cfg.get("parametros_ativos") if isinstance(cfg.get("parametros_ativos"), dict) else {}
    dia_mt5 = (mt5_dados.get("dia") or {}).get("por_ativo") or {}
    posicoes_mt5 = mt5_dados.get("posicoes") if isinstance(mt5_dados.get("posicoes"), list) else []

    flut_mt5_por_ativo: Dict[str, float] = {}
    abertas_mt5_por_ativo: Dict[str, int] = {}
    for p in posicoes_mt5:
        if not isinstance(p, dict):
            continue
        sym = str(p.get("simbolo") or "").strip().upper()
        if not sym:
            continue
        flut_mt5_por_ativo[sym] = flut_mt5_por_ativo.get(sym, 0.0) + float(p.get("lucro_usd") or 0.0) + float(p.get("swap_usd") or 0.0)
        abertas_mt5_por_ativo[sym] = abertas_mt5_por_ativo.get(sym, 0) + 1

    async with _CACHE_CAMINHOS_LOCK:
        caminhos_stats = await asyncio.to_thread(_resumir_caminhos_disco)
    hist_pnl = await asyncio.to_thread(_resumir_historico_pnl)

    ordem_base = list(autorizados)
    extras = sorted(
        (set(giro_permitidos) | set(parametros_ativos.keys()) | set(dia_mt5.keys()) | set(flut_mt5_por_ativo.keys()) | set(hist_pnl.keys()))
        - set(ordem_base)
    )
    lista_ativos = [a for a in (sorted(ordem_base) + extras) if a and a not in ("USDBRL", "HK50")]

    score_min = float(env.get("PONTE_SCORE_MINIMO", "55"))
    giro_max_lado = int(float(env.get("EXECUTOR_GIRO_HEDGE_MAX_LADO", "5")))
    giro_espaco = float(env.get("EXECUTOR_GIRO_HEDGE_ESPACO_BRICKS", "2.0"))
    stop_emerg_padrao = (
        float(env.get("EXECUTOR_GIRO_STOP_EMERG_WIN", "500"))
        if eh_b3 else float(env.get("EXECUTOR_GIRO_STOP_EMERG_USD", "120"))
    )

    itens = []
    for sym in lista_ativos:
        tele = tele_map.get(sym) or {}
        g_at = giro_ativos_map.get(sym) if isinstance(giro_ativos_map.get(sym), dict) else {}
        h_at = g_at.get("hedge") if isinstance(g_at.get("hedge"), dict) else {}
        p_at = parametros_ativos.get(sym) if isinstance(parametros_ativos.get(sym), dict) else {}
        d_hoje = dia_mt5.get(sym) if isinstance(dia_mt5.get(sym), dict) else {}
        d_hist = hist_pnl.get(sym) or {}
        d_cam = caminhos_stats.get(sym) or {}

        preco = float(tele.get("last") or g_at.get("preco") or 0.0)
        point = float(tele.get("point") or h_at.get("tick") or (5.0 if sym.startswith("WIN") else (0.5 if sym.startswith("WDO") else (0.01 if sym in ("XAUUSD", "BTCUSD", "USTEC", "US500", "HK50") else (0.001 if sym.endswith("JPY") else 0.00001)))))
        bid = float(tele.get("bid") or 0.0)
        ask = float(tele.get("ask") or 0.0)
        spread_bps = round((ask - bid) / preco * 10000.0, 2) if (preco > 0 and ask >= bid and bid > 0) else None

        # Brick operacional do robo (b3:config:renko -> giro.hedge.brick -> env)
        brick_env_str = (
            env.get(f"EXECUTOR_GIRO_HEDGE_BRICK_{sym}")
            or (env.get("EXECUTOR_GIRO_HEDGE_BRICK_WIN") if sym.startswith("WIN") else None)
            or (env.get("EXECUTOR_GIRO_HEDGE_BRICK_WDO") if sym.startswith("WDO") else None)
            or (env.get("EXECUTOR_GIRO_HEDGE_BRICK_XAU") if sym == "XAUUSD" else None)
            or (env.get("EXECUTOR_GIRO_HEDGE_BRICK_GBP") if sym == "GBPUSD" else None)
            or (env.get("EXECUTOR_GIRO_HEDGE_BRICK_AUD") if sym == "AUDUSD" else None)
            or (env.get("EXECUTOR_GIRO_HEDGE_BRICK_JPY") if sym.endswith("JPY") else None)
        )
        brick_op = renko_robo.get(sym) or float(h_at.get("brick") or 0.0) or (float(brick_env_str) if brick_env_str else 0.0)
        gain_env_str = env.get(f"EXECUTOR_GIRO_HEDGE_GAIN_{sym}")
        gain_op = (float(gain_env_str) if gain_env_str else 0.0) or float(h_at.get("gain") or 0.0) or brick_op
        brick_pts = round(brick_op / point, 1) if (brick_op > 0 and point > 0) else None
        brick_bps = round(brick_op / preco * 10000.0, 2) if (brick_op > 0 and preco > 0) else None

        lote_giro_str = env.get(f"EXECUTOR_GIRO_LOTE_{sym}") or env.get("EXECUTOR_GIRO_LOTE") or "1.0"
        try:
            lote_giro = float(lote_giro_str)
        except ValueError:
            lote_giro = 1.0
        val_ponto = float(h_at.get("val_ponto") or 0.0)
        if val_ponto <= 0:
            if sym.startswith("WIN"):
                val_ponto = 0.20
            elif sym.startswith("WDO"):
                val_ponto = 10.0
            elif sym == "XAUUSD":
                val_ponto = 100.0
            elif sym in ("BTCUSD", "USTEC", "US500", "HK50"):
                val_ponto = 1.0
            elif sym.endswith("JPY"):
                val_ponto = round(100000.0 / preco, 2) if preco > 0 else 619.2
            elif sym.endswith("USD"):
                val_ponto = 100000.0
            elif sym.startswith("USD") and preco > 0:
                val_ponto = round(100000.0 / preco, 2)
            elif sym.endswith("CAD"):
                val_ponto = 69260.0
            else:
                val_ponto = 100000.0

        tp_estimado = round(gain_op * val_ponto * lote_giro, 2) if (gain_op > 0 and val_ponto > 0 and lote_giro > 0) else None
        stop_emerg_sym_str = env.get(f"EXECUTOR_GIRO_STOP_EMERG_{sym}")
        stop_emerg = float(
            h_at.get("stop_emerg")
            or (float(stop_emerg_sym_str) if stop_emerg_sym_str else 0.0)
            or (
                float(env.get("EXECUTOR_GIRO_STOP_EMERG_WDO", "400")) if sym.startswith("WDO")
                else stop_emerg_padrao
            )
        )
        giro_hab = (not giro_permitidos) or (sym in giro_permitidos)

        # Telemetria config
        lote_tele = float(p_at.get("lote") or env.get(f"EXECUTOR_LOTE_{sym}") or (1.0 if eh_b3 else 0.1))
        sl_pct = float(p_at.get("stop_loss_pct") if p_at.get("stop_loss_pct") is not None else (cfg.get("stop_loss_pct") or 0.15))
        tp_pct = float(p_at.get("take_profit_pct") if p_at.get("take_profit_pct") is not None else (cfg.get("take_profit_pct") or 0.30))
        cooldown_s = float(p_at.get("cooldown_s") if p_at.get("cooldown_s") is not None else (180.0 if eh_b3 else 120.0))
        sl_bps_env = env.get(f"EXECUTOR_STOP_BPS_{sym}")
        tp_bps_env = env.get(f"EXECUTOR_GAIN_BPS_{sym}")

        w_hoje = int(d_hoje.get("wins") or 0)
        l_hoje = int(d_hoje.get("losses") or 0)
        wl_hoje = w_hoje + l_hoje

        max_lado_sym = int(float(env.get(f"EXECUTOR_GIRO_HEDGE_MAX_LADO_{sym}") or h_at.get("max_por_lado") or giro_max_lado))
        espaco_sym = float(env.get(f"EXECUTOR_GIRO_HEDGE_ESPACO_BRICKS_{sym}") or giro_espaco)
        straddle_env = str(env.get(f"EXECUTOR_GIRO_HEDGE_STRADDLE_{sym}") or "").strip().lower()
        straddle_sym = bool(h_at.get("straddle")) if "straddle" in h_at else (straddle_env in {"1", "true", "sim", "yes", "on"})
        z0_env = str(env.get(f"EXECUTOR_GIRO_HEDGE_ZERAR_0X0_{sym}") or "").strip().lower()
        zerar_0x0_sym = bool(h_at.get("zerar_0x0")) if "zerar_0x0" in h_at else (z0_env not in {"0", "false", "nao", "no", "off"})

        macd_zero_ativos = {
            a.strip().upper()
            for a in str(env.get("EXECUTOR_MACD_ZERO_ATIVOS", "BTCUSD")).split(",")
            if a.strip()
        }
        macd_zero_hab = sym in macd_zero_ativos

        itens.append({
            "ativo": sym,
            "autorizado": sym in autorizados,
            "giro_habilitado": giro_hab,
            "macd_zero_habilitado": macd_zero_hab,
            "controle": str((controles_raw or {}).get(sym) or "PLAY").strip().upper(),
            "modo_telemetria": "REVERSAO" if sym in ativos_invertidos else "NORMAL",
            "mercado": {
                "preco": preco,
                "point": point,
                "spread_bps": spread_bps,
                "regime": tele.get("regime"),
                "atr_m1_bps": d_cam.get("atr_medio_bps"),
            },
            "giro": {
                "brick_operacional": brick_op,
                "gain_operacional": gain_op,
                "brick_pts": brick_pts,
                "brick_bps": brick_bps,
                "lote": lote_giro,
                "val_ponto": round(val_ponto, 2),
                "tp_estimado": tp_estimado,
                "stop_emerg": stop_emerg,
                "max_lado": max_lado_sym,
                "espaco_bricks": espaco_sym,
                "straddle": straddle_sym,
                "zerar_0x0": zerar_0x0_sym,
                "qtd_compra": int(h_at.get("qtd_compra") or 0),
                "qtd_venda": int(h_at.get("qtd_venda") or 0),
                "flutuante": round(float(h_at.get("flutuante_brl") or 0.0), 2),
                "realizado_dia": round(float(h_at.get("pnl_realizado_brl") or 0.0), 2),
                "giros_dia": int(h_at.get("giros") or 0),
            },
            "telemetria": {
                "lote": lote_tele,
                "stop_loss_pct": sl_pct,
                "take_profit_pct": tp_pct,
                "stop_bps_efetivo": float(sl_bps_env) if sl_bps_env else round(sl_pct * 100.0, 2),
                "gain_bps_efetivo": float(tp_bps_env) if tp_bps_env else round(tp_pct * 100.0, 2),
                "override_env_bps": bool(sl_bps_env or tp_bps_env),
                "cooldown_s": cooldown_s,
            },
            "hoje": {
                "fechados": int(d_hoje.get("fechados") or 0),
                "wins": w_hoje,
                "losses": l_hoje,
                "wr_pct": round(w_hoje / wl_hoje * 100.0, 1) if wl_hoje > 0 else None,
                "realizado": round(float(d_hoje.get("realizado") or 0.0), 2),
                "comissao": round(float(d_hoje.get("comissao") or 0.0), 2),
                "flutuante_mt5": round(flut_mt5_por_ativo.get(sym, 0.0), 2),
                "posicoes_abertas": abertas_mt5_por_ativo.get(sym, 0),
            },
            "historico": {
                "dias": int(d_hist.get("dias") or 0),
                "fechados": int(d_hist.get("fechados") or 0),
                "wins": int(d_hist.get("wins") or 0),
                "losses": int(d_hist.get("losses") or 0),
                "wr_pct": d_hist.get("wr_pct"),
                "realizado": float(d_hist.get("realizado") or 0.0),
                "comissao": float(d_hist.get("comissao") or 0.0),
            },
            "caminhos": d_cam,
        })

    return {
        "perfil": {
            "mercado": "B3" if eh_b3 else "FOREX",
            "moeda": moeda,
            "simbolo_moeda": simbolo_moeda,
            "conta_demo": cfg.get("conta_demo") or mt5_dados.get("conta"),
            "score_minimo": score_min,
            "giro_modo": env.get("EXECUTOR_GIRO_MODO", "hedge_b3"),
            "giro_max_lado": giro_max_lado,
            "giro_espaco_bricks": giro_espaco,
            "stop_emerg_padrao": stop_emerg_padrao,
            "corr_b3_ativa": eh_b3 and (env.get("PONTE_CORR_B3_ATIVA", "1") != "0"),
            "total_telemetria": len(autorizados),
            "total_giro": sum(1 for it in itens if it["giro_habilitado"]),
            "total_macd_zero": sum(1 for it in itens if it["macd_zero_habilitado"]),
            "macd_zero_ativos": [it["ativo"] for it in itens if it["macd_zero_habilitado"]],
            "macd_stop_zero": str(env.get("EXECUTOR_MACD_STOP_ZERO", "1")).strip().lower() not in {"0", "false", "nao", "off"},
            "macd_zero_lote": float(env.get("EXECUTOR_MACD_ZERO_LOTE", "0.5") or 0.5),
        },
        "ativos": itens,
        "atualizado_em": datetime.now(timezone.utc).isoformat(),
    }


@app.get("/api/laboratorio")
async def obter_laboratorio() -> dict:
    """Regras de saida por ativo, medicao inicial, status das fontes e auto-calibrador."""
    dados = await obter_dados_laboratorio(
        redis=redis_client,
        chave_telemetria=CHAVE_ESTADO_TELEMETRIA,
    )
    if redis_client is not None:
        try:
            bruto_ac = await redis_client.get(CHAVE_AUTOCAL_ESTADO)
            if bruto_ac:
                dados["autocalibrador"] = json.loads(bruto_ac)
        except Exception:
            pass
    return dados


@app.get("/api/laboratorio/otimizacao-parciais")
async def obter_otimizacao_parciais(aplicar: bool = False) -> dict:
    """Calcula os melhores valores de P1, P2, trailing e alvo por ativo via medicao do laboratorio."""
    resultado = await asyncio.to_thread(otimizar_parciais_laboratorio)
    if aplicar:
        redis = get_redis()
        res_apl = await aplicar_parciais_no_redis(
            redis,
            resultado,
            chave_seguranca=CHAVE_CONFIG_SEGURANCA,
        )
        resultado["aplicacao"] = res_apl
    return resultado


@app.post("/api/laboratorio/aplicar-parciais")
async def aplicar_otimizacao_parciais(ativos: Optional[List[str]] = None) -> dict:
    """Otimiza parciais e alvos do laboratorio e persiste em b3:config:seguranca e b3:config:alvos_lab."""
    redis = get_redis()
    resultado = await asyncio.to_thread(otimizar_parciais_laboratorio)
    res_apl = await aplicar_parciais_no_redis(
        redis,
        resultado,
        chave_seguranca=CHAVE_CONFIG_SEGURANCA,
        apenas_ativos=ativos,
    )
    return {**res_apl, "gerado_em": resultado.get("gerado_em"), "ativos": resultado.get("ativos")}


@app.get("/api/laboratorio/autocal-status")
async def obter_status_autocal_laboratorio() -> dict:
    """Retorna configuracao e estado do agendador automatico do Laboratorio."""
    return {
        **_LAB_AUTOCAL_ESTADO,
        "total_caminhos_atual": await asyncio.to_thread(contar_caminhos_disponiveis),
    }


@app.get("/api/autocalibrador")
async def obter_autocalibrador() -> dict:
    """Retorna estado atual, configuracao e historico recente do Auto-Calibrador por regime."""
    redis = get_redis()
    pipe = redis.pipeline()
    pipe.get(CHAVE_AUTOCAL_CONFIG)
    pipe.get(CHAVE_AUTOCAL_ESTADO)
    pipe.lrange(CHAVE_AUTOCAL_HIST, 0, 49)
    cfg_raw, est_raw, hist_raw = await pipe.execute()

    cfg = {"modo_global": "SUGERIR", "pausar_extremo": False, "por_ativo": {}}
    if cfg_raw:
        try:
            dec = json.loads(cfg_raw)
            if isinstance(dec, dict):
                cfg.update(dec)
        except Exception:
            pass

    estado_ac = None
    if est_raw:
        try:
            dec = json.loads(est_raw)
            if isinstance(dec, dict):
                estado_ac = dec
        except Exception:
            pass

    historico = []
    for item in (hist_raw or []):
        try:
            historico.append(json.loads(item))
        except Exception:
            pass

    return {
        "config": cfg,
        "estado": estado_ac,
        "historico": historico,
        "atualizado_em": datetime.now(timezone.utc).isoformat(),
    }


@app.post("/api/autocalibrador/config")
async def salvar_autocalibrador_config(corpo: Dict[str, Any] = Body(...)) -> dict:
    """Atualiza modo do Auto-Calibrador (OFF / SUGERIR / AUTO) sem tocar nas bases manuais."""
    redis = get_redis()
    modos_ok = {"OFF", "SUGERIR", "AUTO"}
    atual = {"modo_global": "SUGERIR", "pausar_extremo": False, "por_ativo": {}}
    try:
        bruto = await redis.get(CHAVE_AUTOCAL_CONFIG)
        if bruto:
            dec = json.loads(bruto)
            if isinstance(dec, dict):
                atual.update(dec)
    except Exception:
        pass

    if "modo_global" in corpo and corpo.get("modo_global") is not None:
        mg = str(corpo.get("modo_global")).strip().upper()
        if mg not in modos_ok:
            raise HTTPException(status_code=400, detail="modo_global invalido (OFF, SUGERIR ou AUTO)")
        atual["modo_global"] = mg

    if "pausar_extremo" in corpo:
        atual["pausar_extremo"] = bool(corpo.get("pausar_extremo"))

    por_ativo = dict(atual.get("por_ativo") or {})
    if "ativo" in corpo and corpo.get("ativo"):
        sym = str(corpo.get("ativo")).strip().upper()
        mv = str(corpo.get("modo") or "").strip().upper()
        if mv == "" or mv == "HERDAR":
            por_ativo.pop(sym, None)
        elif mv in modos_ok:
            por_ativo[sym] = mv
        else:
            raise HTTPException(status_code=400, detail="modo invalido (OFF, SUGERIR, AUTO ou HERDAR)")
    if isinstance(corpo.get("por_ativo"), dict):
        for k, v in corpo["por_ativo"].items():
            sym = str(k or "").strip().upper()
            mv = str(v or "").strip().upper()
            if sym and mv in modos_ok:
                por_ativo[sym] = mv
    atual["por_ativo"] = por_ativo
    atual["atualizado_em"] = datetime.now(timezone.utc).isoformat()

    await redis.set(CHAVE_AUTOCAL_CONFIG, json.dumps(atual, ensure_ascii=False))
    return {"ok": True, "config": atual}


@app.get("/api/otimizacao/renko")
async def obter_otimizacao_renko(refresh: bool = False) -> dict:
    """Otimiza o brick Renko por ativo usando os ticks ja coletados e MACD 12/26/9."""
    redis = get_redis()
    try:
        pipe = redis.pipeline()
        pipe.get(CHAVE_CONFIG_RISCO)
        pipe.hgetall(CHAVE_CONFIG_RENKO)
        pipe.hgetall(CHAVE_CONFIG_SEGURANCA)
        pipe.hgetall(CHAVE_ESTADO_TELEMETRIA)
        pipe.get(CHAVE_EXECUTOR_GIRO)
        cfg_raw, renko_raw, seg_raw, tele_raw, giro_raw = await pipe.execute()
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Falha ao ler dados para otimizacao: {exc}") from exc

    cfg = _decodificar(cfg_raw) or {}
    cfg = cfg if isinstance(cfg, dict) else {}
    giro_dados = _decodificar(giro_raw) or {}
    giro_dados = giro_dados if isinstance(giro_dados, dict) else {}
    giro_ativos = giro_dados.get("ativos") if isinstance(giro_dados.get("ativos"), dict) else {}
    giro_cfg = giro_dados.get("config") if isinstance(giro_dados.get("config"), dict) else {}
    giro_blocos_custom = giro_cfg.get("blocos_custom") if isinstance(giro_cfg.get("blocos_custom"), dict) else {}
    seg_map: Dict[str, Dict[str, Any]] = {}
    for k, v in (seg_raw or {}).items():
        dec = _decodificar(v)
        if isinstance(dec, dict):
            seg_map[str(k).strip().upper()] = dec
    bricks: Dict[str, float] = {}
    for k, v in (renko_raw or {}).items():
        try:
            fv = float(v)
            if fv > 0:
                bricks[str(k).strip().upper()] = fv
        except (TypeError, ValueError):
            pass
    # Fallback do brick operacional real vindo do Giro (evita "--" quando ainda nao foi salvo em b3:config:renko)
    for k, v in giro_blocos_custom.items():
        sym_k = str(k).strip().upper()
        if sym_k not in bricks:
            try:
                fv = float(v)
                if fv > 0:
                    bricks[sym_k] = fv
            except (TypeError, ValueError):
                pass
    for k, st in giro_ativos.items():
        sym_k = str(k).strip().upper()
        if sym_k not in bricks and isinstance(st, dict):
            h_st = st.get("hedge") if isinstance(st.get("hedge"), dict) else {}
            try:
                fv = float(h_st.get("brick") or 0.0)
                if fv > 0:
                    bricks[sym_k] = fv
            except (TypeError, ValueError):
                pass
    tele_map: Dict[str, Dict[str, Any]] = {}
    for k, v in (tele_raw or {}).items():
        dec = _decodificar(v)
        if isinstance(dec, dict):
            tele_map[str(k).strip().upper()] = dec
    points = {}
    precos = {}
    for sym, t in tele_map.items():
        try:
            points[sym] = float(t.get("point") or 0.0)
        except (TypeError, ValueError):
            points[sym] = 0.0
        try:
            precos[sym] = float(t.get("last") or 0.0)
        except (TypeError, ValueError):
            precos[sym] = 0.0

    autorizados = {
        str(a).strip().upper()
        for a in (cfg.get("ativos") or ([cfg.get("ativo")] if cfg.get("ativo") else []))
        if str(a).strip()
    }
    ativos = (autorizados | set(bricks.keys()) | set(tele_map.keys())) - {"USDBRL", "HK50"}
    ativos_ord = sorted(ativos)
    pasta_rel = "dados/caminhos_b3" if _eh_perfil_b3() else "dados/caminhos"
    pasta_abs = os.path.join(_raiz_projeto(), pasta_rel)

    cache: Optional[Dict[str, Any]] = None
    if not refresh:
        bruto = await redis.get(CHAVE_CACHE_OTIMIZACAO)
        if bruto:
            try:
                cache = json.loads(bruto)
            except json.JSONDecodeError:
                cache = None
    usado_cache = cache is not None
    if cache is None or not isinstance(cache, dict) or not isinstance(cache.get("ativos"), dict):
        async with _CACHE_OTIMIZACAO_LOCK:
            if not refresh:
                bruto = await redis.get(CHAVE_CACHE_OTIMIZACAO)
                if bruto:
                    try:
                        cache = json.loads(bruto)
                        usado_cache = True
                    except json.JSONDecodeError:
                        cache = None
            if cache is None or not isinstance(cache, dict) or not isinstance(cache.get("ativos"), dict):
                try:
                    cache = await asyncio.to_thread(
                        otimizar_renko, pasta_abs, ativos_ord, bricks, points, precos, pasta_rel
                    )
                except Exception as exc:
                    logger.exception("falha na otimizacao renko")
                    raise HTTPException(status_code=500, detail=f"Falha ao otimizar Renko: {exc}") from exc
                await redis.set(CHAVE_CACHE_OTIMIZACAO, json.dumps(cache), ex=6 * 3600)
                usado_cache = False

    cache_ativos = cache.get("ativos") if isinstance(cache.get("ativos"), dict) else {}
    itens: List[Dict[str, Any]] = []
    seg_auto_salvos: List[str] = []
    for sym in ativos_ord:
        item = dict(cache_ativos.get(sym) or {})
        item["ativo"] = sym
        brick_atual = bricks.get(sym, float(item.get("brick_atual") or 0.0))
        item["brick_atual"] = brick_atual
        item["point"] = points.get(sym) or item.get("point") or 0.0
        item["preco_atual"] = precos.get(sym) or item.get("preco_ref") or 0.0
        padrao_ativo = _padrao_seguranca_ativo(sym)
        if sym not in seg_map:
            # Auto-persiste o padrao calibrado do ativo ao carregar a pagina (sem sobrescrever customizacoes).
            try:
                await redis.hsetnx(CHAVE_CONFIG_SEGURANCA, sym, json.dumps(padrao_ativo))
                seg_map[sym] = dict(padrao_ativo)
                seg_auto_salvos.append(sym)
            except Exception as exc:
                logger.warning("falha ao auto-persistir seguranca padrao de %s: %s", sym, exc)
        seg_ef = _normalizar_seguranca_usd(seg_map.get(sym), sym)
        eh_padrao = all(abs(seg_ef[k] - padrao_ativo[k]) <= 1e-9 for k in padrao_ativo)
        item["seguranca"] = seg_ef
        item["seguranca_padrao_ativo"] = padrao_ativo
        item["seguranca_origem"] = "padrao" if eh_padrao else "custom"
        candidatos = item.get("candidatos") if isinstance(item.get("candidatos"), list) else []
        tick_match = float(item.get("tick_negociacao") or item["point"] or 0.0)
        atual = None
        if brick_atual > 0:
            atual = next((c for c in candidatos if abs(float(c.get("brick") or 0.0) - brick_atual) <= 1e-9), None)
            if atual is None:
                atual = next((c for c in candidatos if abs(float(c.get("brick") or 0.0) - brick_atual) <= max(1e-9, tick_match * 0.51)), None)
        item["atual"] = atual
        melhor = item.get("melhor") if isinstance(item.get("melhor"), dict) else None
        if melhor and atual:
            item["ganho_bps"] = round(float(melhor.get("pnl_bps") or 0.0) - float(atual.get("pnl_bps") or 0.0), 2)
        else:
            item["ganho_bps"] = None
        itens.append(item)

    if seg_auto_salvos:
        logger.info("seguranca padrao calibrada auto-salva no Redis para: %s", ", ".join(seg_auto_salvos))

    moeda_perfil = _moeda_perfil()
    return {
        "fonte": cache.get("fonte") or pasta_rel,
        "metodo": cache.get("metodo") or "Renko + MACD 12/26/9 liquido (spread + comissao reais por ativo)",
        "gerado_em": cache.get("gerado_em"),
        "servido_em": datetime.now(timezone.utc).isoformat(),
        "cache": usado_cache,
        "moeda": moeda_perfil,
        "simbolo_moeda": _simbolo_moeda(moeda_perfil),
        "seguranca_padrao": dict(SEGURANCA_USD_PADRAO),
        "seguranca_auto_salvos": seg_auto_salvos,
        "total_ativos": len(itens),
        "com_dados": sum(1 for it in itens if not it.get("sem_dados")),
        "ativos": itens,
    }


@app.post("/api/configuracao/ativo")
async def salvar_configuracao_ativo(corpo: Dict[str, Any] = Body(...)) -> dict:
    """Atualiza parametros operacionais individuais de 1 ativo (risco e/ou brick do robo)."""
    redis = get_redis()
    sym = str(corpo.get("ativo") or "").strip().upper()
    if not sym:
        raise HTTPException(status_code=400, detail="Campo 'ativo' obrigatorio")

    resultados: Dict[str, Any] = {"ativo": sym}

    # 1) Bloco operacional do robo (se enviado)
    if corpo.get("brick_size") is not None:
        try:
            brick = float(corpo["brick_size"])
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="brick_size invalido") from exc
        if brick <= 0:
            raise HTTPException(status_code=400, detail="brick_size deve ser > 0")
        cmd_r = ComandoControle(acao="ATUALIZAR_RENKO", ativo=sym, brick_size=brick)
        await redis.hset(CHAVE_CONFIG_RENKO, sym, str(brick))
        await redis.publish(CANAL_COMANDOS, cmd_r.model_dump_json())
        resultados["brick_size"] = brick

    # 2) Parametros de risco da Telemetria por ativo (se enviados)
    tem_risco = any(k in corpo for k in ("stop_loss_pct", "take_profit_pct", "cooldown_s", "lote"))
    if tem_risco:
        cfg_raw = await redis.get(CHAVE_CONFIG_RISCO)
        cfg = _decodificar(cfg_raw) or {}
        if not isinstance(cfg, dict):
            cfg = {}
        params = cfg.get("parametros_ativos") if isinstance(cfg.get("parametros_ativos"), dict) else {}
        atual = dict(params.get(sym) or {})
        try:
            if corpo.get("stop_loss_pct") is not None:
                atual["stop_loss_pct"] = float(corpo["stop_loss_pct"])
            if corpo.get("take_profit_pct") is not None:
                atual["take_profit_pct"] = float(corpo["take_profit_pct"])
            if corpo.get("cooldown_s") is not None:
                atual["cooldown_s"] = float(corpo["cooldown_s"])
            if corpo.get("lote") is not None:
                atual["lote"] = float(corpo["lote"])
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="Parametro de risco invalido") from exc
        if float(atual.get("stop_loss_pct") or 0) <= 0 or float(atual.get("take_profit_pct") or 0) <= 0 or float(atual.get("lote") or 0) <= 0:
            raise HTTPException(status_code=400, detail="stop_loss_pct, take_profit_pct e lote devem ser > 0")
        params[sym] = atual
        cfg["parametros_ativos"] = params
        cfg_model = ConfiguracaoRisco(**cfg)
        payload = cfg_model.model_dump()
        cmd_c = ComandoControle(acao="ATUALIZAR_CONFIGURACAO", configuracao=cfg_model)
        await redis.set(CHAVE_CONFIG_RISCO, json.dumps(payload))
        await redis.publish(CANAL_COMANDOS, cmd_c.model_dump_json())
        resultados["parametros_risco"] = atual

    # 3) Seguranca financeira por ativo: trailing stop e break-even (MACD + Giro Hedge)
    campos_seg = ("break_even_usd", "trailing_gatilho_usd", "trailing_distancia_usd")
    if corpo.get("restaurar_seguranca_padrao"):
        dados_seg = SegurancaUSDAtivo(**_padrao_seguranca_ativo(sym)).model_dump()
        await redis.hset(CHAVE_CONFIG_SEGURANCA, sym, json.dumps(dados_seg))
        resultados["seguranca"] = dados_seg
        resultados["seguranca_origem"] = "padrao"
    elif any(k in corpo for k in campos_seg):
        atual_raw = await redis.hget(CHAVE_CONFIG_SEGURANCA, sym)
        atual = _decodificar(atual_raw) or {}
        if not isinstance(atual, dict):
            atual = {}
        dados_seg = _normalizar_seguranca_usd(atual, sym)
        try:
            for campo in campos_seg:
                if corpo.get(campo) is not None:
                    dados_seg[campo] = float(corpo[campo])
        except (TypeError, ValueError) as exc:
            raise HTTPException(status_code=400, detail="Parametro de seguranca invalido") from exc
        if dados_seg["break_even_usd"] < 0 or dados_seg["trailing_gatilho_usd"] < 0:
            raise HTTPException(status_code=400, detail="break_even_usd e trailing_gatilho_usd devem ser >= 0")
        if dados_seg["trailing_distancia_usd"] <= 0:
            raise HTTPException(status_code=400, detail="trailing_distancia_usd deve ser > 0")
        if dados_seg["trailing_gatilho_usd"] > 0 and dados_seg["trailing_distancia_usd"] > dados_seg["trailing_gatilho_usd"]:
            raise HTTPException(status_code=400, detail="trailing_distancia_usd nao pode ser maior que trailing_gatilho_usd")
        modelo_seg = SegurancaUSDAtivo(**dados_seg)
        dados_seg = modelo_seg.model_dump()
        await redis.hset(CHAVE_CONFIG_SEGURANCA, sym, json.dumps(dados_seg))
        padrao_at = _padrao_seguranca_ativo(sym)
        eh_pad = all(abs(dados_seg[k] - padrao_at[k]) <= 1e-9 for k in padrao_at)
        resultados["seguranca"] = dados_seg
        resultados["seguranca_origem"] = "padrao" if eh_pad else "custom"

    logger.info("configuracao individual salva: %s", resultados)
    return {"status": "salvo", **resultados}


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
    """Bloqueia novas entradas, zera tudo e informa se o MT5 confirmou."""
    redis = get_redis()
    try:
        # Persiste antes de avisar: quem estiver fora do ar ja volta bloqueado.
        await redis.set(CHAVE_BLOQUEIO_PANICO, datetime.now(timezone.utc).isoformat())
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Falha ao falar com o Redis: {exc}") from exc

    logger.warning("Panico acionado: publicando em %s", CANAL_COMANDOS)
    try:
        res = await _executar_comando_mt5_com_resposta(redis, {"acao": "ZERAR_E_BLOQUEAR"}, timeout_s=20.0)
    except Exception as exc:
        motivo = exc.detail if isinstance(exc, HTTPException) else str(exc)
        res = {"ok": False, "restantes": None, "erros": [motivo]}
    return {
        "status": "zerado_e_bloqueado" if res.get("ok") else "bloqueado_sem_confirmacao",
        "acao": "ZERAR_E_BLOQUEAR",
        "bloqueado": True,
        "confirmado": bool(res.get("ok")),
        "restantes": res.get("restantes"),
        "erros": res.get("erros") or [],
    }


@app.post("/api/controle/desbloquear")
async def desbloquear_entradas() -> dict:
    """Libera novas entradas depois do panico."""
    redis = get_redis()
    comando = ComandoControle(acao="DESBLOQUEAR")
    try:
        await redis.delete(CHAVE_BLOQUEIO_PANICO)
        assinantes = await redis.publish(CANAL_COMANDOS, comando.model_dump_json())
    except Exception as exc:
        raise HTTPException(status_code=503, detail=f"Falha ao falar com o Redis: {exc}") from exc
    logger.warning("Bloqueio de panico removido pelo operador")
    return {"status": "liberado", "bloqueado": False, "assinantes_notificados": assinantes}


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


async def _executar_comando_mt5_com_resposta(redis: aioredis.Redis, payload: Dict[str, Any], timeout_s: float = 4.5) -> Dict[str, Any]:
    """Publica um comando para o executor e aguarda a resposta real do MT5 via Redis."""
    req_id = f"{int(time.time() * 1000)}-{os.getpid()}-{id(payload) % 10000}"
    chave_resp = f"b3:cmd:resp:{req_id}"
    chave_lista = f"b3:cmd:resp_list:{req_id}"
    msg = dict(payload)
    msg["req_id"] = req_id
    assinantes = await redis.publish(CANAL_COMANDOS, json.dumps(msg))
    if not assinantes:
        raise HTTPException(status_code=503, detail="Executor nao conectado ao canal de comandos")
    if hasattr(redis, "blpop"):
        try:
            item = await redis.blpop(chave_lista, timeout=max(1, int(timeout_s) + 1))
            if item and len(item) >= 2:
                await redis.delete(chave_resp)
                dec = _decodificar(item[1])
                return dec if isinstance(dec, dict) else {"ok": False, "erro": "Resposta invalida do executor"}
        except Exception:
            pass
    fim = time.monotonic() + timeout_s
    while time.monotonic() < fim:
        bruto = await redis.get(chave_resp)
        if bruto:
            await redis.delete(chave_resp)
            dec = _decodificar(bruto)
            return dec if isinstance(dec, dict) else {"ok": False, "erro": "Resposta invalida do executor"}
        await asyncio.sleep(0.01)
    raise HTTPException(status_code=504, detail="Tempo esgotado aguardando confirmacao do MT5")


@app.post("/api/mt5/posicao/sltp")
async def modificar_sltp_posicao(corpo: Dict[str, Any] = Body(...)) -> dict:
    """Altera SL e/ou TP de uma posicao aberta no MT5 (arraste no grafico — 100% DEMO)."""
    redis = get_redis()
    try:
        ticket = int(corpo.get("ticket") or 0)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Ticket invalido") from exc
    if ticket <= 0:
        raise HTTPException(status_code=400, detail="Ticket obrigatorio")

    sl = corpo.get("sl")
    tp = corpo.get("tp")
    if sl is None and tp is None:
        raise HTTPException(status_code=400, detail="Informe sl ou tp")

    payload: Dict[str, Any] = {"acao": "MODIFICAR_SLTP_TICKET", "ticket": ticket}
    if sl is not None:
        payload["sl"] = float(sl)
    if tp is not None:
        payload["tp"] = float(tp)

    res = await _executar_comando_mt5_com_resposta(redis, payload)
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("erro") or "Falha ao modificar SL/TP no MT5")
    return res


@app.post("/api/mt5/posicao/fechar")
async def fechar_posicao_mt5(corpo: Dict[str, Any] = Body(...)) -> dict:
    """Fecha uma posicao aberta no MT5 pelo ticket (botao X na etiqueta do grafico — 100% DEMO)."""
    redis = get_redis()
    try:
        ticket = int(corpo.get("ticket") or 0)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Ticket invalido") from exc
    if ticket <= 0:
        raise HTTPException(status_code=400, detail="Ticket obrigatorio")

    res = await _executar_comando_mt5_com_resposta(redis, {"acao": "FECHAR_TICKET_MT5", "ticket": ticket})
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("erro") or "Falha ao fechar posicao no MT5")
    return res


@app.post("/api/telemetria/posicao/fechar")
async def fechar_posicao_telemetria(corpo: Dict[str, Any] = Body(...)) -> dict:
    """Encerra somente a posicao de Telemetria do ativo (sem tocar nas pernas do Giro Hedge)."""
    redis = get_redis()
    sym = str(corpo.get("ativo") or "").strip().upper()
    if not sym:
        raise HTTPException(status_code=400, detail="Campo 'ativo' obrigatorio")

    res = await _executar_comando_mt5_com_resposta(redis, {"acao": "FECHAR_TELEMETRIA", "ativo": sym})
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("erro") or "Falha ao encerrar telemetria")
    return res


@app.post("/api/mt5/manual/ordem")
async def enviar_ordem_manual_mt5(corpo: Dict[str, Any] = Body(...)) -> dict:
    """Envia ordem MANUAL (magic=0) via boleta ProfitChart (mercado ou pendente — 100% DEMO)."""
    redis = get_redis()
    sym = str(corpo.get("ativo") or "").strip().upper()
    lado = str(corpo.get("lado") or "").strip().upper()
    modo = str(corpo.get("modo") or "MERCADO").strip().upper()
    if not sym or lado not in ("COMPRA", "VENDA"):
        raise HTTPException(status_code=400, detail="Informe ativo e lado (COMPRA ou VENDA)")
    try:
        volume = float(corpo.get("volume") or 0.0)
        preco = float(corpo.get("preco") or 0.0)
        sl_dist = float(corpo.get("sl_dist") or 0.0)
        tp_dist = float(corpo.get("tp_dist") or 0.0)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Parametros numericos invalidos") from exc
    if volume <= 0:
        raise HTTPException(status_code=400, detail="Volume deve ser > 0")
    if modo == "PENDENTE" and preco <= 0:
        raise HTTPException(status_code=400, detail="Informe o preco para ordem pendente")

    res = await _executar_comando_mt5_com_resposta(
        redis,
        {
            "acao": "ORDEM_MANUAL_MT5",
            "ativo": sym,
            "lado": lado,
            "modo": modo,
            "volume": volume,
            "preco": preco,
            "sl_dist": max(0.0, sl_dist),
            "tp_dist": max(0.0, tp_dist),
        },
        timeout_s=6.0,
    )
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("erro") or "Falha ao enviar ordem manual")
    return res


@app.post("/api/mt5/manual/zerar")
async def zerar_manual_mt5(corpo: Dict[str, Any] = Body(...)) -> dict:
    """Fecha somente posicoes MANUAL (magic=0) do ativo (100% DEMO)."""
    redis = get_redis()
    sym = str(corpo.get("ativo") or "").strip().upper()
    if not sym:
        raise HTTPException(status_code=400, detail="Campo 'ativo' obrigatorio")
    res = await _executar_comando_mt5_com_resposta(
        redis, {"acao": "ZERAR_MANUAL_MT5", "ativo": sym}, timeout_s=6.0
    )
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("erro") or "Falha ao zerar posicoes manuais")
    return res


@app.post("/api/mt5/manual/inverter")
async def inverter_manual_mt5(corpo: Dict[str, Any] = Body(...)) -> dict:
    """Inverte a posicao liquida MANUAL (magic=0) do ativo (100% DEMO)."""
    redis = get_redis()
    sym = str(corpo.get("ativo") or "").strip().upper()
    if not sym:
        raise HTTPException(status_code=400, detail="Campo 'ativo' obrigatorio")
    volume = float(corpo.get("volume") or 0.0)
    res = await _executar_comando_mt5_com_resposta(
        redis, {"acao": "INVERTER_MANUAL_MT5", "ativo": sym, "volume": volume}, timeout_s=7.0
    )
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("erro") or "Falha ao inverter posicao manual")
    return res


@app.post("/api/mt5/manual/cancelar")
async def cancelar_pendente_manual_mt5(corpo: Dict[str, Any] = Body(...)) -> dict:
    """Cancela ordens pendentes MANUAL (magic=0) do ativo ou por ticket (100% DEMO)."""
    redis = get_redis()
    sym = str(corpo.get("ativo") or "").strip().upper()
    try:
        ticket = int(corpo.get("ticket") or 0)
    except (TypeError, ValueError) as exc:
        raise HTTPException(status_code=400, detail="Ticket invalido") from exc
    if not sym and ticket <= 0:
        raise HTTPException(status_code=400, detail="Informe ativo ou ticket")
    res = await _executar_comando_mt5_com_resposta(
        redis, {"acao": "CANCELAR_PENDENTE_MT5", "ativo": sym, "ticket": ticket}, timeout_s=6.0
    )
    if not res.get("ok"):
        raise HTTPException(status_code=400, detail=res.get("erro") or "Falha ao cancelar ordem pendente")
    return res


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
async def obter_operacoes(limit: int = 100, ativo: Optional[str] = None, todos: bool = False, limit_mt5: int = 200) -> dict:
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

    mt5_pos = await _ler_mt5_posicoes(redis)
    if limit_mt5 > 0 and isinstance(mt5_pos, dict):
        dia_m = mt5_pos.get("dia")
        if isinstance(dia_m, dict) and isinstance(dia_m.get("negocios"), list):
            neg = dia_m["negocios"]
            if alvo:
                neg = [n for n in neg if str((n or {}).get("ativo") or "").strip().upper() == alvo]
            dia_m["total_negocios_dia"] = len(neg)
            if len(neg) > limit_mt5:
                dia_m["negocios"] = neg[-limit_mt5:]

    return {
        "decisoes": decisoes,
        "abertas": abertas,
        "estatisticas": stats_raw,
        "mt5_posicoes": mt5_pos,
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
    @app.get("/", include_in_schema=False)
    @app.get("/index.html", include_in_schema=False)
    async def painel_mercado():
        # Sem cache: o navegador externo precisa receber sempre a versao atual do painel.
        return FileResponse(
            _INDEX_HTML,
            headers={
                "Cache-Control": "no-store, no-cache, must-revalidate, max-age=0",
                "Pragma": "no-cache",
                "Expires": "0",
            },
        )

    app.mount("/", StaticFiles(directory=_FRONTEND_DIR, html=True), name="frontend")
