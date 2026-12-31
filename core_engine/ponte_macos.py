#!/usr/bin/env python3
"""Camadas 1, 2, 4, 6 e 7 - ciclo rapido da ponte com o MT5.

O MQL5 so tem sockets CLIENTE, entao este processo e o listener TCP na
porta 5555 e aceita uma conexao por grafico (um EA ``PonteMacB3`` em cada
ativo: hoje USTEC, USDBRL e BTCUSD). Mantem uma janela de 150 ticks POR ATIVO e,
para cada ativo, calcula:

  * agressao de compra  -> ticks com ``flags & 32``
  * agressao de venda   -> ticks com ``flags & 64``
  * delta               -> volume agredido comprador - vendedor
  * imbalance do book   -> (book_bid - book_ask) / (book_bid + book_ask)

Detecta Absorcao/Exaustao (volume agredido alto + amplitude de preco baixa
+ defesa passiva no topo do book) por ativo, somente quando o regime em
``b3:estado:ia`` nao for TENDENCIA_ALTA, TENDENCIA_BAIXA ou BLOQUEADO.
A janela nunca mistura simbolos: ticks de USTEC e USDBRL ficam separados,
porque as escalas de preco e de volume sao incomparaveis.

Travas deterministicas: horario B3 (09:05-17:15, America/Sao_Paulo, dias
uteis) e ``robo_ativo`` de ``b3:config:risco``. Cripto (BTCUSD e variantes)
nao passa pela janela da B3, porque negocia 24h.
Publica telemetria em
``b3:canal:telemetria`` e escuta ``ZERAR_E_BLOQUEAR`` em
``b3:canal:comandos``, repassando ``ZERAR`` ao EA.

Uso:
    .venv/bin/python core_engine/ponte_macos.py
"""

from __future__ import annotations

import asyncio
import json
import logging
import math
import os
import sys
import time
from collections import deque
from datetime import datetime, timezone
from typing import Any, Deque, Dict, List, Optional
from zoneinfo import ZoneInfo

import redis.asyncio as aioredis
from dotenv import load_dotenv

try:
    from caminhos_mt5 import dir_mt5_files
except ImportError:  # executado como modulo (python -m core_engine.ponte_macos)
    from core_engine.caminhos_mt5 import dir_mt5_files

try:
    from indicadores.macd import MACDCalculator, MACDParams
except ImportError:  # mesmo fallback de caminhos_mt5
    from core_engine.indicadores.macd import MACDCalculator, MACDParams


def _resolver_env_file() -> Optional[str]:
    for i, arg in enumerate(sys.argv[1:], start=1):
        if arg == "--env-file" and i + 1 < len(sys.argv):
            return sys.argv[i + 1]
        if arg.startswith("--env-file="):
            return arg.split("=", 1)[1]
    return os.getenv("B3_ENV_FILE") or None


_ENV_FILE = _resolver_env_file()
load_dotenv(_ENV_FILE, override=bool(_ENV_FILE)) if _ENV_FILE else load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [ponte] %(message)s")
logger = logging.getLogger("ponte_macos")

HOST_EA = os.getenv("PONTE_HOST", "127.0.0.1")
PORTA_EA = int(os.getenv("PONTE_PORTA", "5555"))

# Fallback por arquivo: o MT5 sob Wine recusa SocketConnect com erro 4014
# ("funcao nao permitida") mesmo com o IP na whitelist, mas o EA sempre pode
# escrever em MQL5\Files. O EA grava ponte_tele_<ativo>.json e le
# ponte_cmd_<ativo>.txt; aqui so lemos/escrevemos essa pasta.
# Windows nativo: %APPDATA%\MetaQuotes\Terminal\<ID>\MQL5\Files
# macOS (Wine): caminho antigo. PONTE_DIR_MT5 tem prioridade.
DIR_MT5_ARQUIVOS = str(dir_mt5_files())
INTERVALO_ARQUIVO_S = float(os.getenv("PONTE_INTERVALO_ARQUIVO", "0.01"))
PREFIXO_TELE = "ponte_tele_"
PREFIXO_CMD = "ponte_cmd_"

CHAVE_ESTADO_IA = "b3:estado:ia"
CHAVE_ESTADO_TELEMETRIA = "b3:estado:telemetria"
CHAVE_CONFIG_RISCO = "b3:config:risco"
CHAVE_CONTROLE_ATIVOS = "b3:controle:ativos"
# Bloqueio global do panico: existe = bloqueado; so sai com DESBLOQUEAR.
CHAVE_BLOQUEIO_PANICO = "b3:controle:bloqueio"
# Zera a ordem mae e o Giro na mesma gravacao: uma nao pode apagar a outra.
CMD_ZERAR_TUDO = "ZERAR\nGIRO_ZERAR"
CANAL_TELEMETRIA = os.getenv("REDIS_CANAL_TELEMETRIA", "b3:canal:telemetria")
CANAL_COMANDOS = os.getenv("REDIS_CANAL_COMANDOS", "b3:canal:comandos")
CANAL_EXECUCAO = os.getenv("REDIS_CANAL_EXECUCAO", "b3:canal:execucao")

# Bits do campo "flags" do snapshot (ver PonteMacB3.mq5).
FLAG_TICK = 1
FLAG_BOOK = 2
FLAG_AGRESSAO_COMPRA = 32
FLAG_AGRESSAO_VENDA = 64

JANELA_TICKS = int(os.getenv("PONTE_JANELA_TICKS_MAX", "600"))
# Tempo minimo entre publicacoes por ativo (segundos). 0.1 = ate 10 leituras/s.
THROTTLE_TELEMETRIA_S = float(os.getenv("PONTE_THROTTLE_TELEMETRIA_S", "0.05"))
INTERVALO_LOG_ATIVO_S = 1.0
CACHE_CONFIG_S = 1.0

# Parametros base do detector de absorcao/exaustao.
MIN_TICKS_ABSORCAO = 10
JANELA_AGRESSAO_TICKS = 30        # fallback caso nao haja perfil/frequencia
LIMIAR_VOLUME_AGREDIDO = float(os.getenv("PONTE_LIMIAR_VOLUME_AGREDIDO", "1.30"))
LIMIAR_AMPLITUDE_BPS = float(os.getenv("PONTE_LIMIAR_AMPLITUDE_BPS", "10.0"))
LIMIAR_TENDENCIA_M1_BPS = float(os.getenv("PONTE_LIMIAR_TENDENCIA_M1_BPS", "3.0"))
ATIVOS_ALTA_VOL = {"XAUUSD", "BTCUSD", "USTEC", "US500"}

# Calibracao por ativo e frequencia de ticks (janela de fluxo ~6s, tendencia ~15s):
# (agressao_base, tend_base, limiar_vol, limiar_amp_bps, limiar_tend_bps)
PERFIL_TELEMETRIA_ATIVO: Dict[str, Tuple[int, int, float, float, float]] = {
    # Alta frequencia / alta volatilidade
    "USTEC":  (60, 120, 1.35, 18.0, 5.0),
    "BTCUSD": (60, 120, 1.35, 22.0, 6.0),
    "XAUUSD": (55, 110, 1.35, 16.0, 4.5),
    "WING27": (60, 120, 1.35, 16.0, 4.5),
    # Media frequencia
    "US500":  (40,  80, 1.30, 11.0, 3.5),
    "EURUSD": (35,  70, 1.30,  9.0, 3.0),
    "GBPUSD": (35,  70, 1.30, 10.0, 3.2),
    "USDJPY": (35,  70, 1.30, 10.0, 3.2),
    # Menor frequencia / range mais curto
    "AUDUSD": (24,  50, 1.25,  7.5, 2.5),
    "AUDCAD": (22,  45, 1.25,  7.0, 2.5),
    "USDCAD": (24,  50, 1.25,  7.5, 2.5),
    "USDCHF": (24,  50, 1.25,  7.5, 2.5),
    "WDOF27": (28,  60, 1.25,  8.0, 2.5),
}
LIMIAR_DEFESA_BOOK = 0.20         # imbalance minimo indicando defesa passiva
JANELA_BOOK_PERSISTENCIA = int(os.getenv("PONTE_JANELA_BOOK_PERSISTENCIA", "10"))    # anti-spoofing: media dos ultimos N snapshots de DOM
SCORE_MINIMO_SINAL = float(os.getenv("PONTE_SCORE_MINIMO", "55.0"))                  # piso de confianca (0..100) para aprovar sinal
# Correlacao inversa B3 (WIN x WDO): bonus/penalidade no score e bloqueio em divergencia forte
CORR_B3_ATIVA = os.getenv("PONTE_CORR_B3_ATIVA", "1").strip().lower() not in {"0", "false", "nao", "off"}
CORR_B3_BLOQUEAR_FORTE = os.getenv("PONTE_BLOQUEAR_DIVERGENCIA_B3", "1").strip().lower() not in {"0", "false", "nao", "off"}
CORR_B3_BONUS = float(os.getenv("PONTE_CORR_B3_BONUS", "12.0"))
CORR_B3_PENALIDADE = float(os.getenv("PONTE_CORR_B3_PENALIDADE", "15.0"))
CORR_B3_VAR_CONF_BPS = float(os.getenv("PONTE_CORR_B3_VAR_CONF_BPS", "1.5"))
CORR_B3_VAR_DIV_BPS = float(os.getenv("PONTE_CORR_B3_VAR_DIV_BPS", "2.0"))
CORR_B3_VAR_BLOQ_BPS = float(os.getenv("PONTE_CORR_B3_VAR_BLOQ_BPS", "3.5"))
ATIVOS_INVERTER_EXEC = {
    a.strip().upper()
    for a in os.getenv("EXECUTOR_INVERTER_ATIVOS", "").split(",")
    if a.strip()
}
# Cambio na MetaQuotes-Demo publica profundidade quase simetrica (imbalance ~0).
# Abaixo deste desvio o book nao serve para medir defesa passiva.
TOLERANCIA_IMBALANCE_BOOK = 0.02

REGIMES_SEM_ABSORCAO = {"TENDENCIA_ALTA", "TENDENCIA_BAIXA", "BLOQUEADO"}

# Tendencia medida na propria janela, usada quando b3:estado:ia esta vazio.
JANELA_TENDENCIA_TICKS = 60       # ticks usados para medir a tendencia
LIMIAR_TENDENCIA_BPS = 3.0        # movimento minimo, em bps, para haver tendencia

# Ativos que negociam 24h: nao dependem da janela da B3.
ATIVOS_24H = {
    ativo.strip().upper()
    for ativo in os.getenv("PONTE_ATIVOS_24H", "USTEC,US500,USDJPY,BTCUSD").split(",")
    if ativo.strip()
}

# Ativos ignorados pela ponte (nao entram na telemetria nem no Redis).
ATIVOS_IGNORADOS = {
    ativo.strip().upper()
    for ativo in os.getenv("PONTE_ATIVOS_IGNORADOS", "").split(",")
    if ativo.strip()
}

# Alguns simbolos (cripto na MetaQuotes-Demo) nao tem book: o imbalance fica
# sempre 0 e o detector nunca dispararia. Nesse caso mantem as outras travas
# (agressao alta + preco travado) e usa o lado do fluxo agressor.
ABSORCAO_SEM_BOOK = os.getenv("PONTE_ABSORCAO_SEM_BOOK", "1").lower() not in {"0", "false", "nao"}
ABSORCAO_SEM_BOOK_MODO = os.getenv("PONTE_ABSORCAO_SEM_BOOK_MODO", "reversao").strip().lower()
LIMIAR_AGRESSAO_LIQUIDA = float(os.getenv("PONTE_LIMIAR_AGRESSAO_SEM_BOOK", "0.10"))
# Filtro MACD (histograma direcao_macd): compra so acima de zero, venda so abaixo.
# Por padrao vale para todos os ativos (B3 e Forex).
# PONTE_MACD_BLOQUEAR_CONTRARIO=0 desliga; PONTE_MACD_BLOQUEAR_ATIVOS="X,Y" limita a lista.
_macd_bloq_todos = os.getenv("PONTE_MACD_BLOQUEAR_CONTRARIO", "1").strip().lower() not in {"0", "false", "nao", "off", ""}
_macd_bloq_lista = os.getenv("PONTE_MACD_BLOQUEAR_ATIVOS", "").strip()
if _macd_bloq_lista:
    MACD_BLOQUEAR_ATIVOS = {a.strip().upper() for a in _macd_bloq_lista.split(",") if a.strip()}
else:
    MACD_BLOQUEAR_ATIVOS = set() if not _macd_bloq_todos else None  # None = todos

# Modo sombra F0: MACD calculado sobre ticks (mid bid/ask) ao lado do M1.
# HOJE NAO ALIMENTA NENHUMA ORDEM: serve para comparar cruzamentos e latencia.
# PONTE_MACD_SHADOW_TICKS=0 desliga; estado e snapshot vivem com TTL no Redis.
MACD_SHADOW_TICKS = (
    os.getenv("PONTE_MACD_SHADOW_TICKS", "1").strip().lower() not in {"0", "false", "nao", "off", ""}
)
MACD_SHADOW_DEADZONE_BPS = float(os.getenv("PONTE_MACD_SHADOW_DEADZONE_BPS", "0.1"))
MACD_SHADOW_MIN_AMOSTRAS = int(os.getenv("PONTE_MACD_SHADOW_MIN_AMOSTRAS", "60"))
MACD_SHADOW_MAX_AGE_S = float(os.getenv("PONTE_MACD_SHADOW_MAX_AGE_S", "15.0"))
MACD_SHADOW_TTL_S = int(os.getenv("PONTE_MACD_SHADOW_TTL_S", "900"))
MACD_SHADOW_SALVO_S = float(os.getenv("PONTE_MACD_SHADOW_SALVO_S", "5.0"))
CHAVE_MACD_SHADOW = "b3:indicadores:macd:shadow"
CHAVE_MACD_SHADOW_STATE = "b3:indicadores:macd:shadow:state"
CHAVE_CONFIG_RENKO = "b3:config:renko"

BRICK_PADRAO_MACD: Dict[str, float] = {
    "USTEC": 5.0,
    "US500": 0.5,
    "HK50": 15.0,
    "BTCUSD": 15.0,
    "XAUUSD": 3.5,
    "USDJPY": 0.09,
    "AUDJPY": 0.09,
    "CADJPY": 0.09,
    "AUDUSD": 0.0004,
    "AUDCAD": 0.0005,
    "GBPUSD": 0.0008,
    "USDCAD": 0.0007,
    "USDCHF": 0.0005,
    "EURUSD": 0.0006,
    "WIN": 75.0,
    "IND": 75.0,
    "WDO": 3.0,
    "DOL": 3.0,
}

# Nomes aceitos para o mesmo ativo (o MT5 manda o simbolo cru).
ALIASES_ATIVOS = {
    "BITCOIN": "BTCUSD",
    "BTC": "BTCUSD",
    "BTCUSDT": "BTCUSD",
    "BTCUSDM": "BTCUSD",
    "MBTUSD": "BTCUSD",
    "XBTUSD": "BTCUSD",
}
SUFIXOS_ATIVO = (".A", ".M", "_I", ".R", "#")


def canonizar_ativo(simbolo: str) -> str:
    """Canoniza o simbolo do MT5 para o nome usado na telemetria/config."""
    chave = simbolo.strip().upper()
    if chave in ALIASES_ATIVOS:
        return ALIASES_ATIVOS[chave]
    for sufixo in SUFIXOS_ATIVO:
        if chave.endswith(sufixo):
            base = chave[: -len(sufixo)]
            return ALIASES_ATIVOS.get(base, base)
    return chave


def mercado_24h(ativo: str) -> bool:
    """Cripto negocia 24h; o nome exato varia por broker (BTCUSD, BTCUSD.a...)."""
    return ativo in ATIVOS_24H or ativo.startswith(("BTC", "XBT"))

TZ_B3 = ZoneInfo("America/Sao_Paulo")
ABERTURA = (9, 5)
FECHAMENTO = (17, 15)


def url_redis() -> str:
    """URL do Redis; o nome ``redis`` do compose vira loopback fora do Docker."""
    url = os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0")
    if url.startswith("redis://redis:"):
        url = url.replace("redis://redis:", "redis://127.0.0.1:", 1)
    return url


def dentro_do_horario_b3(agora: Optional[datetime] = None) -> bool:
    """True entre 09:05 e 17:15 em dias uteis (fuso de Sao Paulo)."""
    agora = agora or datetime.now(TZ_B3)
    if agora.weekday() >= 5:
        return False
    abertura = agora.replace(hour=ABERTURA[0], minute=ABERTURA[1], second=0, microsecond=0)
    fechamento = agora.replace(hour=FECHAMENTO[0], minute=FECHAMENTO[1], second=0, microsecond=0)
    return abertura <= agora <= fechamento


def _media(valores: List[float]) -> float:
    return sum(valores) / len(valores) if valores else 0.0


class PonteMacOS:
    """Ciclo rapido: snapshots do EA, metricas de fluxo e travas de risco."""

    def __init__(self) -> None:
        self.redis = aioredis.from_url(url_redis(), decode_responses=True)
        # Uma janela independente por ativo (chave = simbolo do MT5).
        self.janelas: Dict[str, Deque[Dict[str, Any]]] = {}
        # Um EA por grafico/ativo: varias conexoes simultaneas na mesma porta.
        self.escritores: "set[asyncio.StreamWriter]" = set()
        self.bloqueado_por_comando = False
        self._config: Dict[str, Any] = {}
        self._config_ts = 0.0
        self._pausados: "set[str]" = set()
        self._controle_ts = 0.0
        self._ia: Dict[str, Any] = {}
        self._ia_ts = 0.0
        # Throttle independente: um ativo com muito fluxo nao abafa o outro.
        self._ultima_telemetria: Dict[str, float] = {}
        self._ultimo_log: Dict[str, float] = {}
        # Ultimo payload por ativo aguardando publicacao em lote.
        self._fila_pub: Dict[str, str] = {}
        self._publicar_evento = asyncio.Event()
        # Fallback por arquivo: assinatura (mtime_ns, tamanho) ja processada.
        self._assinaturas: Dict[str, Any] = {}
        self._ativos_arquivo: "set[str]" = set()
        # Ativo canonico -> simbolo cru do MT5 (nome dos arquivos de comando).
        self.simbolos: Dict[str, str] = {}
        # Historico de velas M1 completas por ativo ({ts_vela: (o, h, l, c, v)}) para EMA, ATR, VWAP e faixa 60m.
        self._velas_m1: Dict[str, Dict[int, tuple]] = {}
        # EMA do indicador de direcao (estilo MACD) por ativo: fluxo liquido suavizado.
        self._ema_macd: Dict[str, Dict[str, float]] = {}
        # Tijolos Renko por ativo para o indicador MACD baseado em bloco (sem depender de M1).
        self._renko_cfg: Dict[str, Any] = {}
        self._renko_cfg_ts = 0.0
        self._renko_macd: Dict[str, Dict[str, Any]] = {}
        # Modo sombra F0: MACD incremental por tick por ativo, com estado persistido.
        self._macd_shadow: Dict[str, MACDCalculator] = {}
        self._macd_shadow_salvo: Dict[str, float] = {}
        # Controle de volume cumulativo legado por ativo: ativo -> (ts_bar1m, vol_anterior)
        self._ultimo_vol_bar: Dict[str, tuple[int, float]] = {}

    def _normalizar_vol_tick(self, ativo: str, dados: Dict[str, Any]) -> float:
        """Extrai volume real por tick; se vier iVolume cumulativo legado, converte em delta."""
        if "vol_tick" in dados and dados.get("vol_tick") is not None:
            try:
                vt = float(dados["vol_tick"])
                return vt if vt > 0 else 1.0
            except (TypeError, ValueError):
                pass
        try:
            vol_bruto = float(dados.get("vol") or 0.0)
        except (TypeError, ValueError):
            vol_bruto = 0.0
        bar = dados.get("bar1m")
        ts_bar = int(bar.get("t") or bar.get("time") or 0) if isinstance(bar, dict) else 0
        prev = self._ultimo_vol_bar.get(ativo)
        self._ultimo_vol_bar[ativo] = (ts_bar, vol_bruto)
        if vol_bruto <= 0:
            return 1.0
        if prev is not None and ts_bar > 0 and prev[0] == ts_bar and vol_bruto >= prev[1]:
            delta = vol_bruto - prev[1]
            return delta if delta > 0 else 1.0
        # Se mudou de barra ou nao ha referencia, limita picos artificiais de barra acumulada
        return min(vol_bruto, 50.0) if prev is None else max(1.0, min(vol_bruto, 50.0))

    async def semear_velas_m1(self) -> None:
        """Carrega velas M1 ja salvas no Redis (b3:historico:velas1m:*) para EMA/ATR/VWAP imediatos."""
        semeados = 0
        try:
            chaves = await self.redis.keys("b3:historico:velas1m:*")
            for chave in chaves:
                ativo = canonizar_ativo(str(chave).rsplit(":", 1)[-1])
                bruto = await self.redis.get(chave)
                if not bruto:
                    continue
                velas = json.loads(bruto)
                if not isinstance(velas, list):
                    continue
                mapa = self._velas_m1.setdefault(ativo, {})
                for v in velas[-300:]:
                    if isinstance(v, dict):
                        ts = int(v.get("t") or v.get("time") or 0)
                        c = float(v.get("c") or v.get("close") or 0.0)
                        o = float(v.get("o") or v.get("open") or c)
                        h = float(v.get("h") or v.get("high") or max(o, c))
                        lo = float(v.get("l") or v.get("low") or min(o, c))
                        vol = float(v.get("v") or v.get("vol") or 1.0)
                        if ts > 0 and c > 0:
                            mapa[ts] = (o, h, lo, c, max(1.0, vol))
                if mapa:
                    semeados += 1
        except Exception as exc:
            logger.warning("nao consegui semear velas M1 do Redis: %s", exc)
        logger.info("contexto M1 (EMA/ATR/VWAP) semeado para %d ativo(s)", semeados)

    async def _macd_shadow_calculadora(self, ativo: str) -> MACDCalculator:
        """Calculadora do MACD sombra (F0); restaura o estado do Redis se houver."""
        calc = self._macd_shadow.get(ativo)
        if calc is not None:
            return calc
        estado: Dict[str, Any] = {}
        try:
            bruto = await self.redis.hget(CHAVE_MACD_SHADOW_STATE, ativo)
            if bruto:
                estado = json.loads(bruto)
        except (TypeError, ValueError, json.JSONDecodeError) as exc:
            logger.warning("estado MACD shadow corrompido (%s): %s", ativo, exc)
        if estado:
            try:
                calc = MACDCalculator.from_state(estado)
            except (TypeError, ValueError, KeyError) as exc:
                logger.warning("falha ao restaurar MACD shadow (%s): %s", ativo, exc)
                calc = None
        if calc is None:
            calc = MACDCalculator(
                MACDParams(
                    min_amostras=MACD_SHADOW_MIN_AMOSTRAS,
                    deadzone_bps=MACD_SHADOW_DEADZONE_BPS,
                    max_age_s=MACD_SHADOW_MAX_AGE_S,
                )
            )
        self._macd_shadow[ativo] = calc
        return calc

    async def _macd_shadow_alimentar(
        self, ativo: str, snapshot: Dict[str, Any], hist_m1: float
    ) -> Dict[str, Any]:
        """F0 em sombra: atualiza o MACD por tick e compara com o hist M1.

        Nunca bloqueia a telemetria e nao alimenta decisao de ordem; o resultado
        fica disponivel no payload e no Redis apenas para observacao.
        """
        calc = await self._macd_shadow_calculadora(ativo)
        bid = float(snapshot.get("bid") or 0.0)
        ask = float(snapshot.get("ask") or 0.0)
        preco = (bid + ask) / 2.0 if bid > 0.0 and ask > 0.0 else float(snapshot.get("last") or 0.0)
        ts = float(snapshot.get("ts_unix") or 0.0) or time.time()
        snap = calc.atualizar(preco, ts)

        lado_m1 = 1 if hist_m1 > 0.0 else (-1 if hist_m1 < 0.0 else 0)
        comparacao = {
            "lado_m1": lado_m1,
            "lado_tick": snap["lado"],
            "concorda": bool(snap["pronto"] and lado_m1 != 0 and snap["lado"] == lado_m1),
        }

        agora = time.monotonic()
        if agora - self._macd_shadow_salvo.get(ativo, 0.0) >= MACD_SHADOW_SALVO_S:
            self._macd_shadow_salvo[ativo] = agora
            try:
                pipe = self.redis.pipeline()
                pipe.hset(CHAVE_MACD_SHADOW, ativo, json.dumps(snap))
                pipe.hset(CHAVE_MACD_SHADOW_STATE, ativo, json.dumps(calc.to_state()))
                pipe.expire(CHAVE_MACD_SHADOW, MACD_SHADOW_TTL_S)
                pipe.expire(CHAVE_MACD_SHADOW_STATE, MACD_SHADOW_TTL_S)
                await pipe.execute()
            except Exception as exc:
                logger.debug("falha ao persistir MACD shadow (%s): %s", ativo, exc)
        return {"tick": snap, "comparacao": comparacao}

    def _atualizar_vela_m1(self, ativo: str, bar: Any) -> None:
        if not isinstance(bar, dict):
            return
        try:
            ts = int(bar.get("t") or bar.get("time") or 0)
            c = float(bar.get("c") or bar.get("close") or 0.0)
            o = float(bar.get("o") or bar.get("open") or c)
            h = float(bar.get("h") or bar.get("high") or max(o, c))
            lo = float(bar.get("l") or bar.get("low") or min(o, c))
            vol = float(bar.get("v") or bar.get("vol") or 1.0)
        except (TypeError, ValueError):
            return
        if ts <= 0 or c <= 0:
            return
        mapa = self._velas_m1.setdefault(ativo, {})
        mapa[ts] = (o, h, lo, c, max(1.0, vol))
        if len(mapa) > 320:
            cortar = sorted(mapa.keys())[:-300]
            for k in cortar:
                mapa.pop(k, None)

    @staticmethod
    def _ema_tendencia(closes: List[float], curto: int, longo: int, limiar_bps: float) -> Optional[str]:
        if len(closes) < longo:
            return None
        e_c = closes[0]
        e_l = closes[0]
        kc = 2.0 / (curto + 1.0)
        kl = 2.0 / (longo + 1.0)
        for c in closes[1:]:
            e_c = c * kc + e_c * (1.0 - kc)
            e_l = c * kl + e_l * (1.0 - kl)
        ultimo = closes[-1]
        if ultimo <= 0:
            return None
        desvio_bps = (e_c - e_l) / ultimo * 10000.0
        if desvio_bps >= limiar_bps:
            return "TENDENCIA_ALTA"
        if desvio_bps <= -limiar_bps:
            return "TENDENCIA_BAIXA"
        return "LATERAL"

    def tendencia_m1(self, ativo: str) -> Optional[str]:
        """Calcula tendencia estrutural real (EMA20 vs EMA60 em M1)."""
        mapa = self._velas_m1.get(ativo)
        if not mapa or len(mapa) < 60:
            return None
        closes = [mapa[t][3] for t in sorted(mapa.keys())[-180:]]
        limiar = LIMIAR_TENDENCIA_M1_BPS * (2.0 if ativo in ATIVOS_ALTA_VOL else 1.0)
        return self._ema_tendencia(closes, 20, 60, limiar)

    def contexto_estrutural(self, ativo: str, preco_atual: float) -> Dict[str, Any]:
        """Calcula VWAP rolante, ATR M1 (14), faixa 60m e tendencia M5 a partir das velas M1."""
        out: Dict[str, Any] = {
            "atr_m1_bps": None,
            "atr_ratio": None,
            "vwap": None,
            "dist_vwap_bps": None,
            "vwap_z": None,
            "pos_faixa_60m": None,
            "tendencia_m5": None,
        }
        mapa = self._velas_m1.get(ativo)
        if not mapa or preco_atual <= 0:
            return out
        chaves = sorted(mapa.keys())
        velas = [mapa[t] for t in chaves[-240:]]

        # 1) ATR M1 (14) e ATR medio (60) em bps
        if len(velas) >= 16:
            trs = []
            for i in range(1, len(velas)):
                _, h, lo, _, _ = velas[i]
                prev_c = velas[i - 1][3]
                tr = max(h - lo, abs(h - prev_c), abs(lo - prev_c))
                trs.append(tr)
            atr14 = _media(trs[-14:])
            atr60 = _media(trs[-60:]) if len(trs) >= 30 else atr14
            out["atr_m1_bps"] = round(atr14 / preco_atual * 10000.0, 2)
            out["atr_ratio"] = round(atr14 / atr60, 2) if atr60 > 1e-12 else 1.0

        # 2) VWAP rolante (ultimas 120 velas M1 = 2h) + desvio-padrao
        rec_vwap = velas[-120:]
        if len(rec_vwap) >= 10:
            soma_v = 0.0
            soma_pv = 0.0
            tps = []
            vols = []
            for _, h, lo, c, v in rec_vwap:
                tp = (h + lo + c) / 3.0
                w = max(1.0, float(v))
                tps.append(tp)
                vols.append(w)
                soma_v += w
                soma_pv += tp * w
            if soma_v > 0:
                vwap = soma_pv / soma_v
                var_v = sum(w * ((tp - vwap) ** 2) for tp, w in zip(tps, vols, strict=False)) / soma_v
                dp = math.sqrt(max(0.0, var_v))
                out["vwap"] = round(vwap, 5)
                out["dist_vwap_bps"] = round((preco_atual - vwap) / vwap * 10000.0, 2) if vwap > 0 else 0.0
                out["vwap_z"] = round((preco_atual - vwap) / dp, 2) if dp > 1e-9 else 0.0

        # 3) Posicao estrutural na faixa das ultimas 60 velas M1 (0 = fundo, 1 = topo)
        rec_60 = velas[-60:]
        if len(rec_60) >= 10:
            hi60 = max(v[1] for v in rec_60)
            lo60 = min(v[2] for v in rec_60)
            amp60 = hi60 - lo60
            if amp60 > 1e-9:
                pos = max(0.0, min(1.0, (preco_atual - lo60) / amp60))
                out["pos_faixa_60m"] = round(pos, 3)

        # 4) Tendencia M5 (EMA9 vs EMA21 sobre velas agregadas de 5 min)
        if len(chaves) >= 105:
            buckets_m5: Dict[int, float] = {}
            for t in chaves[-240:]:
                buckets_m5[t // 300] = mapa[t][3]
            closes_m5 = [buckets_m5[b] for b in sorted(buckets_m5.keys())]
            limiar_m5 = LIMIAR_TENDENCIA_M1_BPS * (2.5 if ativo in ATIVOS_ALTA_VOL else 1.5)
            out["tendencia_m5"] = self._ema_tendencia(closes_m5, 9, 21, limiar_m5)

        return out

    def _ativo_inverso_b3(self, ativo: str) -> Optional[str]:
        """Devolve o ativo de correlacao inversa na B3 (WIN <-> WDO), se presente na ponte."""
        u = (ativo or "").strip().upper()
        if u.startswith(("WIN", "IND")):
            alvo_pref = ("WDO", "DOL")
        elif u.startswith(("WDO", "DOL")):
            alvo_pref = ("WIN", "IND")
        else:
            return None
        candidatos = list(self.janelas.keys()) + list(self._velas_m1.keys())
        for sym in candidatos:
            su = str(sym).strip().upper()
            if su.startswith(alvo_pref):
                return su
        return None

    def correlacao_inversa_b3(self, ativo: str, lado_sinal: str) -> Dict[str, Any]:
        """Mede confluencia/divergencia do par inverso B3 (WIN x WDO) sobre o lado efetivo."""
        res: Dict[str, Any] = {
            "par": None,
            "lado_efetivo": lado_sinal,
            "status": "INDISPONIVEL",
            "var_bps": 0.0,
            "delta_liq": 0.0,
            "ajuste_score": 0.0,
            "bloquear": False,
        }
        if not CORR_B3_ATIVA:
            return res
        par = self._ativo_inverso_b3(ativo)
        if not par:
            return res
        u = (ativo or "").strip().upper()
        lado_ef = (
            ("VENDA" if lado_sinal == "COMPRA" else "COMPRA")
            if u in ATIVOS_INVERTER_EXEC and lado_sinal in ("COMPRA", "VENDA")
            else lado_sinal
        )
        res["par"] = par
        res["lado_efetivo"] = lado_ef

        jan_par = list(self.janelas.get(par, ()))[-JANELA_AGRESSAO_TICKS:]
        precos_par = [float(s.get("last") or 0.0) for s in jan_par if float(s.get("last") or 0.0) > 0]
        var_bps = 0.0
        delta_liq = 0.0
        if len(precos_par) >= 4:
            n_slice = max(1, len(precos_par) // 3)
            p_ini = _media(precos_par[:n_slice])
            p_fim = _media(precos_par[-n_slice:])
            if p_ini > 0:
                var_bps = (p_fim - p_ini) / p_ini * 10000.0
            m_par = self.metricas(jan_par)
            tot_ag = m_par["agressao_compra"] + m_par["agressao_venda"]
            if tot_ag > 0:
                delta_liq = m_par["delta"] / tot_ag
        else:
            # Fallback pelas ultimas 5 velas M1 caso a janela de ticks ainda esteja curta
            mapa_par = self._velas_m1.get(par) or {}
            if len(mapa_par) >= 5:
                ks = sorted(mapa_par.keys())[-5:]
                p_ini = mapa_par[ks[0]][3]
                p_fim = mapa_par[ks[-1]][3]
                if p_ini > 0:
                    var_bps = (p_fim - p_ini) / p_ini * 10000.0

        res["var_bps"] = round(var_bps, 2)
        res["delta_liq"] = round(delta_liq, 3)

        # Correlacao inversa: COMPRA no ativo espera par caindo (sinal_esperado = -1);
        # VENDA no ativo espera par subindo (sinal_esperado = +1).
        sinal_esperado = -1.0 if lado_ef == "COMPRA" else 1.0
        alinhamento_var = var_bps * sinal_esperado       # > 0 = confluente, < 0 = divergente
        alinhamento_delta = delta_liq * sinal_esperado   # > 0 = confluente, < 0 = divergente

        if (
            CORR_B3_BLOQUEAR_FORTE
            and alinhamento_var <= -CORR_B3_VAR_BLOQ_BPS
            and alinhamento_delta <= -0.25
        ):
            res["status"] = "DIVERGENCIA_FORTE"
            res["ajuste_score"] = -CORR_B3_PENALIDADE
            res["bloquear"] = True
        elif alinhamento_var >= CORR_B3_VAR_CONF_BPS or (alinhamento_var >= 0.5 and alinhamento_delta >= 0.20):
            res["status"] = "CONFLUENTE"
            res["ajuste_score"] = CORR_B3_BONUS
        elif alinhamento_var <= -CORR_B3_VAR_DIV_BPS and alinhamento_delta <= -0.15:
            res["status"] = "DIVERGENTE"
            res["ajuste_score"] = -CORR_B3_PENALIDADE
        else:
            res["status"] = "NEUTRO"
            res["ajuste_score"] = 0.0
        return res

    async def ler_config_renko(self) -> Dict[str, Any]:
        agora = time.monotonic()
        if self._renko_cfg_ts and agora - self._renko_cfg_ts < CACHE_CONFIG_S:
            return self._renko_cfg
        dados: Dict[str, Any] = {}
        try:
            tipo = await self.redis.type(CHAVE_CONFIG_RENKO)
            if isinstance(tipo, bytes):
                tipo = tipo.decode("utf-8", errors="ignore")
            if tipo == "hash":
                hmap = await self.redis.hgetall(CHAVE_CONFIG_RENKO)
                blocos: Dict[str, float] = {}
                for k, v in (hmap or {}).items():
                    ks = k.decode("utf-8", errors="ignore") if isinstance(k, bytes) else str(k)
                    vs = v.decode("utf-8", errors="ignore") if isinstance(v, bytes) else str(v)
                    try:
                        fv = float(vs)
                        if fv > 0:
                            blocos[ks.strip().upper()] = fv
                    except (TypeError, ValueError):
                        pass
                dados = {"blocos_custom": blocos}
            elif tipo == "string":
                dados = await self._ler_cache(CHAVE_CONFIG_RENKO, self._renko_cfg, 0.0)
        except Exception as exc:
            logger.warning("erro ao ler %s: %s", CHAVE_CONFIG_RENKO, exc)
            return self._renko_cfg
        if dados:
            self._renko_cfg = dados
            self._renko_cfg_ts = agora
        return self._renko_cfg

    def _brick_para_ativo(self, ativo: str, preco: float) -> float:
        sym = (ativo or "").strip().upper()
        cfg = self._renko_cfg if isinstance(self._renko_cfg, dict) else {}
        for campo in ("blocos_custom", "blocos"):
            mapa = cfg.get(campo)
            if isinstance(mapa, dict) and sym in mapa:
                try:
                    val = float(mapa[sym])
                    if val > 0:
                        return val
                except (TypeError, ValueError):
                    pass
        if sym in BRICK_PADRAO_MACD:
            return BRICK_PADRAO_MACD[sym]
        for pref, val in (("WIN", 75.0), ("IND", 75.0), ("WDO", 3.0), ("DOL", 3.0), ("BTC", 15.0)):
            if sym.startswith(pref):
                return val
        return max(1e-5, preco * 0.0005) if preco > 0 else 1.0

    def _atualizar_renko_macd(self, ativo: str, preco: float, brick: float) -> int:
        """Atualiza a serie de fechamentos de blocos Renko do ativo e devolve o indice do bloco atual."""
        if preco <= 0.0 or brick <= 0.0:
            return 0
        st = self._renko_macd.get(ativo)
        if st is None or abs(float(st.get("brick") or 0.0) - brick) > 1e-9:
            closes: Deque[float] = deque(maxlen=240)
            mapa = self._velas_m1.get(ativo) or {}
            hist_closes = [
                float(v[3])
                for _, v in sorted(mapa.items())
                if isinstance(v, (tuple, list)) and len(v) >= 4 and float(v[3]) > 0.0
            ]
            ref = round(hist_closes[0] / brick) * brick if hist_closes else round(preco / brick) * brick
            idx = 0
            for px in hist_closes[1:]:
                passos = 0
                while px >= ref + brick - 1e-9 and passos < 100:
                    ref += brick
                    closes.append(ref)
                    idx += 1
                    passos += 1
                passos = 0
                while px <= ref - brick + 1e-9 and passos < 100:
                    ref -= brick
                    closes.append(ref)
                    idx += 1
                    passos += 1
            st = {"brick": brick, "ref": ref, "closes": closes, "idx": idx}
            self._renko_macd[ativo] = st

        ref = float(st["ref"])
        closes = st["closes"]
        idx = int(st["idx"])
        passos = 0
        while preco >= ref + brick - 1e-9 and passos < 50:
            ref += brick
            closes.append(ref)
            idx += 1
            passos += 1
        passos = 0
        while preco <= ref - brick + 1e-9 and passos < 50:
            ref -= brick
            closes.append(ref)
            idx += 1
            passos += 1
        st["ref"] = ref
        st["idx"] = idx
        return idx

    def indicador_direcao(self, ativo: str, janela_recente: List[Dict[str, Any]]) -> Dict[str, float]:
        """MACD classico (12/26/9) sobre os fechamentos dos blocos Renko do ativo.

        Usa o tamanho de bloco (brick) de cada ativo; recorre a M1 apenas enquanto nao ha blocos.
        Positivo = histograma comprador; negativo = histograma vendedor.
        """
        st_renko = self._renko_macd.get(ativo)
        closes = list(st_renko["closes"]) if st_renko and st_renko.get("closes") else []
        if len(closes) < 2:
            mapa = self._velas_m1.get(ativo) or {}
            closes = [
                float(v[3])
                for _, v in sorted(mapa.items())
                if isinstance(v, (tuple, list)) and len(v) >= 4 and float(v[3]) > 0.0
            ]
        if not closes:
            return {"macd": 0.0, "sinal": 0.0, "hist": 0.0}
        alpha_fast = 2.0 / (12.0 + 1.0)
        alpha_slow = 2.0 / (26.0 + 1.0)
        alpha_sig = 2.0 / (9.0 + 1.0)
        pc = pl = closes[0]
        sc = 0.0
        macd_bps = 0.0
        hist = 0.0
        for px in closes:
            pc = px * alpha_fast + pc * (1.0 - alpha_fast)
            pl = px * alpha_slow + pl * (1.0 - alpha_slow)
            macd_bps = (pc - pl) / px * 10000.0
            sc = macd_bps * alpha_sig + sc * (1.0 - alpha_sig)
            hist = macd_bps - sc
        return {"macd": round(macd_bps, 4), "sinal": round(sc, 4), "hist": round(hist, 4)}

    def janela_de(self, ativo: str) -> Deque[Dict[str, Any]]:
        """Janela circular do ativo, criada sob demanda."""
        if ativo not in self.janelas:
            self.janelas[ativo] = deque(maxlen=JANELA_TICKS)
        return self.janelas[ativo]

    @staticmethod
    def _perfil_telemetria(ativo: str, janela: Sequence[Dict[str, Any]]) -> Dict[str, Any]:
        """Calcula janelas e limiares calibrados pelo ativo e sua frequencia de ticks ao vivo."""
        sym = str(ativo or "").strip().upper()
        base = PERFIL_TELEMETRIA_ATIVO.get(sym)
        if base is None:
            if sym in ATIVOS_ALTA_VOL:
                base = (55, 110, LIMIAR_VOLUME_AGREDIDO, LIMIAR_AMPLITUDE_BPS * 2.0, LIMIAR_TENDENCIA_BPS * 1.5)
            else:
                base = (JANELA_AGRESSAO_TICKS, JANELA_TENDENCIA_TICKS, LIMIAR_VOLUME_AGREDIDO, LIMIAR_AMPLITUDE_BPS, LIMIAR_TENDENCIA_BPS)
        ag_base, tend_base, lim_vol, lim_amp, lim_tend = base

        ticks_s = 0.0
        n = len(janela)
        if n >= 15:
            t0 = float(janela[0].get("ts_unix") or janela[0].get("ts") or 0.0)
            t1 = float(janela[-1].get("ts_unix") or janela[-1].get("ts") or 0.0)
            dt = t1 - t0
            if dt >= 1.0:
                ticks_s = (n - 1) / dt

        if ticks_s > 0.0:
            # Alvo ~6s de fluxo recente e ~15s de tendencia local, limitado a [0.6x, 2.0x] da base
            ag_ticks = int(round(max(ag_base * 0.6, min(ag_base * 2.0, ticks_s * 6.0))))
            tend_ticks = int(round(max(tend_base * 0.6, min(tend_base * 2.0, ticks_s * 15.0))))
        else:
            ag_ticks = ag_base
            tend_ticks = tend_base

        return {
            "ticks_por_seg": round(ticks_s, 2),
            "janela_agressao_ticks": max(15, min(140, ag_ticks)),
            "janela_tendencia_ticks": max(30, min(240, tend_ticks)),
            "limiar_volume": lim_vol,
            "limiar_amplitude_bps": lim_amp,
            "limiar_tendencia_bps": lim_tend,
        }

    @staticmethod
    def ativos_autorizados(configuracao: Dict[str, Any]) -> set:
        """Ativos que podem operar segundo b3:config:risco.

        ``ativos`` (lista) tem prioridade; sem ela, vale o campo unico
        ``ativo`` (contrato antigo do dashboard). Sem nenhum dos dois a
        lista fica vazia e nenhum ativo opera.
        """
        lista = configuracao.get("ativos")
        if isinstance(lista, list):
            autorizados = {str(item).strip().upper() for item in lista if str(item).strip()}
            if autorizados:
                return autorizados
        unico = configuracao.get("ativo")
        if unico:
            return {str(unico).strip().upper()}
        return set()

    # ------------------------------------------------------------------ Redis
    async def _ler_cache(
        self, chave: str, atual: Dict[str, Any], ts: float
    ) -> Dict[str, Any]:
        agora = time.monotonic()
        if ts and agora - ts < CACHE_CONFIG_S:
            return atual
        try:
            bruto = await self.redis.get(chave)
        except Exception as exc:
            logger.warning("erro ao ler cache %s: %s", chave, exc)
            return atual
        if bruto is None:
            return {}
        try:
            dados = json.loads(bruto)
        except json.JSONDecodeError:
            logger.warning("valor invalido em %s", chave)
            return {}
        return dados if isinstance(dados, dict) else {}

    async def ler_configuracao(self) -> Dict[str, Any]:
        agora = time.monotonic()
        if not self._config_ts or agora - self._config_ts >= CACHE_CONFIG_S:
            self._config = await self._ler_cache(CHAVE_CONFIG_RISCO, {}, 0.0)
            self._config_ts = agora
        return self._config

    async def ler_controle(self) -> "set[str]":
        """Ativos pausados pelo operador (cache curto)."""
        agora = time.monotonic()
        if self._controle_ts and agora - self._controle_ts < CACHE_CONFIG_S:
            return self._pausados
        self._controle_ts = agora
        try:
            bruto = await self.redis.hgetall(CHAVE_CONTROLE_ATIVOS)
            self.bloqueado_por_comando = bool(await self.redis.get(CHAVE_BLOQUEIO_PANICO))
        except Exception:
            return self._pausados
        self._pausados = {
            str(ativo).strip().upper()
            for ativo, estado in bruto.items()
            if str(estado).strip().upper() == "PAUSE"
        }
        return self._pausados

    async def ler_estado_ia(self) -> Dict[str, Any]:
        self._ia = await self._ler_cache(CHAVE_ESTADO_IA, self._ia, self._ia_ts)
        self._ia_ts = time.monotonic()
        return self._ia

    # ------------------------------------------------------------- comandos
    def _escrever_comando_arquivo(self, ativo: str, comando: str) -> bool:
        """Deixa o comando em ponte_cmd_<ativo>.txt para o EA ler."""
        caminho = os.path.join(DIR_MT5_ARQUIVOS, f"{PREFIXO_CMD}{ativo}.txt")
        temporario = caminho + ".tmp"
        try:
            os.makedirs(DIR_MT5_ARQUIVOS, exist_ok=True)
            with open(temporario, "w", encoding="utf-8") as arquivo:
                arquivo.write(comando + "\n")
            os.replace(temporario, caminho)
            return True
        except OSError as exc:
            logger.error("falha ao gravar comando em %s: %s", caminho, exc)
            return False

    async def _enviar_aos_eas(self, comando: str) -> bool:
        """Transmite o comando a todos os EAs (socket e/ou arquivo)."""
        enviados = 0
        for escritor in list(self.escritores):
            try:
                escritor.write((comando + "\n").encode("utf-8"))
                await escritor.drain()
                enviados += 1
            except OSError as exc:
                logger.error("falha ao enviar %s ao EA: %s", comando, exc)
                self.escritores.discard(escritor)

        # Comando por arquivo usa o nome que o EA conhece (simbolo do MT5).
        alvos = set(self._ativos_arquivo)
        for ativo in self.janelas:
            alvos.add(self.simbolos.get(ativo, ativo))
        for simbolo in sorted(alvos):
            if self._escrever_comando_arquivo(simbolo, comando):
                enviados += 1

        if enviados:
            logger.info("-> EA (socket=%d / arquivo=%d): %s",
                        len(self.escritores), len(self._ativos_arquivo), comando)
        else:
            logger.warning("sem canal para o EA; comando %s nao enviado", comando)
        return enviados > 0

    async def _tratar_comando(self, dados: Any) -> None:
        texto = dados.decode("utf-8", "replace") if isinstance(dados, bytes) else str(dados)
        self._config_ts = 0.0  # forca releitura da configuracao
        try:
            acao = json.loads(texto).get("acao")
        except (json.JSONDecodeError, AttributeError):
            acao = texto.strip()
        logger.info("comando recebido: %s", acao)

        if acao == "ZERAR_E_BLOQUEAR":
            self.bloqueado_por_comando = True
            try:
                await self.redis.set(CHAVE_BLOQUEIO_PANICO, datetime.now(TZ_B3).isoformat())
            except Exception as exc:
                logger.error("bloqueio de panico nao persistido: %s", exc)
            await self._enviar_aos_eas(CMD_ZERAR_TUDO)
        elif acao == "DESBLOQUEAR":
            self.bloqueado_por_comando = False
            self._controle_ts = 0.0
            logger.warning("bloqueio de panico liberado pelo operador")
        elif acao in {"CONTROLE_ATIVO", "ZERAR_ATIVO"}:
            try:
                dados = json.loads(texto)
            except json.JSONDecodeError:
                dados = {}
            ativo = str(dados.get("ativo") or "").strip().upper()
            if not ativo:
                return
            if acao == "CONTROLE_ATIVO":
                controle = str(dados.get("controle") or "").upper()
                if controle == "PAUSE":
                    self._pausados.add(ativo)
                elif controle == "PLAY":
                    self._pausados.discard(ativo)
                self._controle_ts = 0.0
                logger.info("controle operador %s -> %s", ativo, controle)
            else:
                simbolo = self.simbolos.get(ativo, ativo)
                if self._escrever_comando_arquivo(simbolo, CMD_ZERAR_TUDO):
                    logger.warning("ZERAR manual enviado ao EA de %s", simbolo)

    async def escutar_comandos(self) -> None:
        pubsub = self.redis.pubsub()
        await pubsub.subscribe(CANAL_COMANDOS)
        logger.info("escutando %s", CANAL_COMANDOS)
        async for mensagem in pubsub.listen():
            if mensagem.get("type") != "message":
                continue
            await self._tratar_comando(mensagem.get("data"))

    # -------------------------------------------------------------- metricas
    def metricas(self, janela: List[Dict[str, Any]]) -> Dict[str, Any]:
        if not janela:
            return {
                "agressao_compra": 0.0,
                "agressao_venda": 0.0,
                "delta": 0.0,
                "imbalance": 0.0,
                "amplitude_bps": 0.0,
                "volume_medio": 0.0,
                "ticks": 0,
            }
        volume_compra = sum(float(s["vol"]) for s in janela if s["flags"] & FLAG_AGRESSAO_COMPRA)
        volume_venda = sum(float(s["vol"]) for s in janela if s["flags"] & FLAG_AGRESSAO_VENDA)
        if volume_compra + volume_venda <= 0:
            # Sem flags de agressao (comum no cambio em modo arquivo): usa a
            # direcao do preco medio entre snapshots como proxy do agressor.
            anterior = 0.0
            for snapshot in janela:
                bid = float(snapshot.get("bid") or 0.0)
                ask = float(snapshot.get("ask") or 0.0)
                if bid <= 0 or ask <= 0:
                    continue
                meio = (bid + ask) / 2
                if anterior > 0 and meio != anterior:
                    if meio > anterior:
                        volume_compra += float(snapshot["vol"])
                    else:
                        volume_venda += float(snapshot["vol"])
                anterior = meio
        precos = [float(s["last"]) for s in janela if float(s["last"]) > 0]
        ultimo = janela[-1]
        book_bid = float(ultimo.get("book_bid") or 0.0)
        book_ask = float(ultimo.get("book_ask") or 0.0)
        profundidade = book_bid + book_ask
        imbalance = (book_bid - book_ask) / profundidade if profundidade > 0 else 0.0
        # Anti-spoofing: persistencia do imbalance nos ultimos N snapshots com book real
        imbs_recentes = []
        for s in janela[-max(3, JANELA_BOOK_PERSISTENCIA):]:
            bb = float(s.get("book_bid") or 0.0)
            ba = float(s.get("book_ask") or 0.0)
            if bb + ba > 0:
                imbs_recentes.append((bb - ba) / (bb + ba))
        imbalance_medio = _media(imbs_recentes) if imbs_recentes else imbalance
        preco_medio = _media(precos)
        amplitude_bps = (
            (max(precos) - min(precos)) / preco_medio * 10000.0 if precos and preco_medio else 0.0
        )
        bid_u = float(ultimo.get("bid") or 0.0)
        ask_u = float(ultimo.get("ask") or 0.0)
        mid_u = (bid_u + ask_u) / 2.0 if (bid_u > 0 and ask_u > 0) else preco_medio
        spread_bps = ((ask_u - bid_u) / mid_u * 10000.0) if (bid_u > 0 and ask_u > bid_u and mid_u > 0) else 0.0
        return {
            "agressao_compra": volume_compra,
            "agressao_venda": volume_venda,
            "delta": volume_compra - volume_venda,
            "imbalance": imbalance,
            "imbalance_medio": round(imbalance_medio, 4),
            "amplitude_bps": amplitude_bps,
            "spread_bps": round(spread_bps, 2),
            "volume_medio": _media([float(s["vol"]) for s in janela]),
            "ticks": len(janela),
        }

    @staticmethod
    def book_disponivel(janela: List[Dict[str, Any]]) -> bool:
        """Ha profundidade real? Cripto na MetaQuotes-Demo nao publica book."""
        for snapshot in reversed(janela):
            if float(snapshot.get("book_bid") or 0.0) > 0 and float(snapshot.get("book_ask") or 0.0) > 0:
                return True
        return False

    @staticmethod
    def book_util(janela: List[Dict[str, Any]]) -> bool:
        """O book tem profundidade que se move?

        No cambio a profundidade fica sempre simetrica (imbalance ~0), entao o
        book nao indica defesa passiva; neste caso vale o caminho por agressao.
        """
        if not PonteMacOS.book_disponivel(janela):
            return False
        for snapshot in janela:
            bid = float(snapshot.get("book_bid") or 0.0)
            ask = float(snapshot.get("book_ask") or 0.0)
            if bid > 0 and ask > 0:
                imbalance = (bid - ask) / (bid + ask)
                if abs(imbalance) >= TOLERANCIA_IMBALANCE_BOOK:
                    return True
        return False

    @classmethod
    def regime_local(cls, janela: List[Dict[str, Any]], ativo: str = "") -> Optional[str]:
        """Tendencia medida pelos ultimos ticks (calibrada por ativo e frequencia)."""
        perfil = cls._perfil_telemetria(ativo, janela)
        j_tend = int(perfil["janela_tendencia_ticks"])
        lim_tend = float(perfil["limiar_tendencia_bps"])
        if len(janela) < j_tend:
            return None
        recorte = janela[-j_tend:]
        meios = [
            (float(s.get("bid") or 0.0) + float(s.get("ask") or 0.0)) / 2
            for s in recorte
            if float(s.get("bid") or 0.0) > 0 and float(s.get("ask") or 0.0) > 0
        ]
        if len(meios) < j_tend:
            return None
        terco = max(5, j_tend // 3)
        inicio = _media(meios[:terco])
        fim = _media(meios[-terco:])
        if inicio <= 0:
            return None
        deslocamento_bps = (fim - inicio) / inicio * 10000.0
        if deslocamento_bps >= lim_tend:
            return "TENDENCIA_ALTA"
        if deslocamento_bps <= -lim_tend:
            return "TENDENCIA_BAIXA"
        return "LATERAL"

    @staticmethod
    def _confirmacao_preco(janela: List[Dict[str, Any]], lado: str) -> bool:
        """Verifica micro-rejeicao nos ultimos 8 ticks (nao renovando extremo contra o sinal)."""
        precos = [float(s.get("last") or 0.0) for s in janela[-8:] if float(s.get("last") or 0.0) > 0]
        if len(precos) < 3:
            return False
        ult = precos[-1]
        if lado == "COMPRA":
            return ult > min(precos[:-1])
        return ult < max(precos[:-1])

    def _calcular_score_sinal(
        self,
        lado: str,
        vol_ratio: float,
        imbalance_medio: float,
        liquida: float,
        sem_book: bool,
        tendencia_m1: Optional[str],
        ctx: Dict[str, Any],
        spread_bps: float,
        confirmacao: bool,
    ) -> tuple[float, Dict[str, float]]:
        """Pontua a confiabilidade do sinal de 0 a 100 em 5 pilares transparentes."""
        # 1) Fluxo / Volume real (0..25)
        p_fluxo = min(25.0, max(0.0, (vol_ratio - 1.0) / 1.5 * 25.0))

        # 2) Defesa passiva no DOM ou forca de agressao liquida (0..20)
        if not sem_book:
            p_defesa = min(20.0, max(0.0, abs(imbalance_medio) / 0.50 * 20.0))
        else:
            p_defesa = min(20.0, max(0.0, liquida / 0.60 * 20.0))

        # 3) Contexto estrutural: extremo de faixa 60m + banda VWAP (0..25)
        pos60 = ctx.get("pos_faixa_60m")
        vwap_z = ctx.get("vwap_z")
        p_faixa = 7.0
        if isinstance(pos60, (int, float)):
            if lado == "COMPRA":
                p_faixa = 15.0 if pos60 <= 0.25 else (10.0 if pos60 <= 0.45 else 4.0)
            else:
                p_faixa = 15.0 if pos60 >= 0.75 else (10.0 if pos60 >= 0.55 else 4.0)
        p_vwap = 5.0
        if isinstance(vwap_z, (int, float)):
            if (lado == "COMPRA" and vwap_z <= -0.8) or (lado == "VENDA" and vwap_z >= 0.8):
                p_vwap = 10.0
            elif abs(vwap_z) <= 0.5:
                p_vwap = 7.0
            else:
                p_vwap = 3.0
        p_estrutura = min(25.0, p_faixa + p_vwap)

        # 4) Confluencia Multi-Timeframe M1 + M5 (0..15)
        t_m5 = ctx.get("tendencia_m5")
        lado_tend = "TENDENCIA_ALTA" if lado == "COMPRA" else "TENDENCIA_BAIXA"
        lado_contra = "TENDENCIA_BAIXA" if lado == "COMPRA" else "TENDENCIA_ALTA"
        p_mtf = 9.0
        if t_m5 == lado_tend and tendencia_m1 == lado_tend:
            p_mtf = 15.0
        elif t_m5 == lado_tend or (t_m5 == "LATERAL" and tendencia_m1 in (lado_tend, "LATERAL", None)):
            p_mtf = 12.0
        elif t_m5 == lado_contra:
            p_mtf = 2.0

        # 5) Qualidade de execucao: ATR saudavel + spread baixo + micro-confirmacao (0..15)
        p_exec = 0.0
        atr_ratio = ctx.get("atr_ratio")
        if atr_ratio is None or (0.40 <= float(atr_ratio) <= 2.50):
            p_exec += 6.0
        elif 0.25 <= float(atr_ratio) <= 3.20:
            p_exec += 3.0
        if spread_bps <= 1.5:
            p_exec += 5.0
        elif spread_bps <= 3.0:
            p_exec += 2.5
        if confirmacao:
            p_exec += 4.0

        total = round(p_fluxo + p_defesa + p_estrutura + p_mtf + p_exec, 1)
        detalhe = {
            "fluxo": round(p_fluxo, 1),
            "defesa": round(p_defesa, 1),
            "estrutura": round(p_estrutura, 1),
            "mtf": round(p_mtf, 1),
            "execucao": round(p_exec, 1),
        }
        return total, detalhe

    def _avaliar_fluxo_extremo(self, regime: Optional[str], ativo: str) -> Optional[Dict[str, Any]]:
        """Nucleo comum de volume agredido alto + amplitude travada (absorcao/exaustao)."""
        if regime == "BLOQUEADO":
            return None
        janela = list(self.janelas.get(ativo, ()))
        if len(janela) < MIN_TICKS_ABSORCAO:
            return None
        dados = self.metricas(janela)
        perfil = self._perfil_telemetria(ativo, janela)
        recente = janela[-int(perfil["janela_agressao_ticks"]):]
        dados_recentes = self.metricas(recente)
        agressao_total = dados["agressao_compra"] + dados["agressao_venda"]
        agressao_recente = dados_recentes["agressao_compra"] + dados_recentes["agressao_venda"]
        referencia = agressao_total / len(janela) * len(recente)
        if referencia <= 0 or agressao_recente < float(perfil["limiar_volume"]) * referencia:
            return None
        vol_ratio = round(agressao_recente / referencia, 3)
        dados = dados_recentes
        limiar_amp = float(perfil["limiar_amplitude_bps"])
        if dados["amplitude_bps"] > limiar_amp:
            return None

        delta = dados["delta"]
        imbalance = dados["imbalance"]
        imbalance_medio = float(dados.get("imbalance_medio", imbalance))
        sem_book = not self.book_util(janela)
        agressao = dados["agressao_compra"] + dados["agressao_venda"]
        liquida = abs(delta) / agressao if agressao > 0 else 0.0
        if sem_book:
            if not ABSORCAO_SEM_BOOK:
                return None
            if liquida < LIMIAR_AGRESSAO_LIQUIDA or delta == 0:
                return None
            lado = ("COMPRA" if delta > 0 else "VENDA") if ABSORCAO_SEM_BOOK_MODO == "tendencia" else ("VENDA" if delta > 0 else "COMPRA")
        elif delta > 0 and imbalance_medio <= -LIMIAR_DEFESA_BOOK:
            lado = "COMPRA"
        elif delta < 0 and imbalance_medio >= LIMIAR_DEFESA_BOOK:
            lado = "VENDA"
        else:
            return None

        return {
            "lado": lado,
            "vol_ratio": vol_ratio,
            "amplitude_bps": float(dados.get("amplitude_bps") or 0.0),
            "delta": float(delta),
            "liquida": round(liquida, 4),
            "imbalance_medio": round(imbalance_medio, 4),
            "sem_book": sem_book,
            "preco": float(janela[-1].get("last") or 0.0),
        }

    def detectar_exaustao(self, regime: Optional[str], ativo: str) -> Optional[Dict[str, Any]]:
        """Exaustao pura de fluxo/book no extremo da perna (sem bloqueio por MACD ou tendencia M1)."""
        base = self._avaliar_fluxo_extremo(regime, ativo)
        if not base:
            return None
        lado_raw = str(base["lado"]).upper()
        lado_efetivo = (
            ("VENDA" if lado_raw == "COMPRA" else "COMPRA")
            if ativo in ATIVOS_INVERTER_EXEC else lado_raw
        )
        return {
            "lado": lado_efetivo,
            "lado_original": lado_raw,
            "vol_ratio": base["vol_ratio"],
            "amplitude_bps": base["amplitude_bps"],
            "delta": base["delta"],
            "liquida": base["liquida"],
            "preco": base["preco"],
            "sem_book": base["sem_book"],
            "ts": time.time(),
        }

    def detectar_absorcao(self, regime: Optional[str], ativo: str, ind_macd: Optional[Dict[str, float]] = None) -> Optional[Dict[str, Any]]:
        """Absorcao/exaustao: volume real por tick, book persistente, VWAP/ATR/M5 e Score 0-100."""
        if regime == "BLOQUEADO":
            return None
        janela = list(self.janelas.get(ativo, ()))
        if len(janela) < MIN_TICKS_ABSORCAO:
            return None

        dados = self.metricas(janela)
        perfil = self._perfil_telemetria(ativo, janela)
        recente = janela[-int(perfil["janela_agressao_ticks"]):]
        dados_recentes = self.metricas(recente)
        agressao_total = dados["agressao_compra"] + dados["agressao_venda"]
        agressao_recente = dados_recentes["agressao_compra"] + dados_recentes["agressao_venda"]
        referencia = agressao_total / len(janela) * len(recente)
        if referencia <= 0 or agressao_recente < float(perfil["limiar_volume"]) * referencia:
            return None
        vol_ratio = round(agressao_recente / referencia, 3)
        dados = dados_recentes
        limiar_amp = float(perfil["limiar_amplitude_bps"])
        if dados["amplitude_bps"] > limiar_amp:
            return None

        delta = dados["delta"]
        imbalance = dados["imbalance"]
        imbalance_medio = float(dados.get("imbalance_medio", imbalance))
        sem_book = not self.book_util(janela)
        agressao = dados["agressao_compra"] + dados["agressao_venda"]
        liquida = abs(delta) / agressao if agressao > 0 else 0.0
        if sem_book:
            if not ABSORCAO_SEM_BOOK:
                return None
            if liquida < LIMIAR_AGRESSAO_LIQUIDA or delta == 0:
                return None
            if ABSORCAO_SEM_BOOK_MODO == "tendencia":
                lado = "COMPRA" if delta > 0 else "VENDA"
            else:
                lado = "VENDA" if delta > 0 else "COMPRA"
        elif delta > 0 and imbalance_medio <= -LIMIAR_DEFESA_BOOK:
            lado = "COMPRA"  # compradores agridem, defesa persistente no ask
        elif delta < 0 and imbalance_medio >= LIMIAR_DEFESA_BOOK:
            lado = "VENDA"   # vendedores agridem, defesa persistente no bid
        else:
            return None

        # Lado que sera executado (EXECUTOR_INVERTER_ATIVOS) para alinhar o filtro ao grafico.
        lado_efetivo = (
            ("VENDA" if lado == "COMPRA" else "COMPRA")
            if ativo in ATIVOS_INVERTER_EXEC else lado
        )
        # Filtro MACD pelo histograma (direcao_macd): compra so na janela positiva,
        # venda so na janela negativa. O mesmo campo usado no grafico.
        _bloquear_macd = (
            MACD_BLOQUEAR_ATIVOS is None
            or (isinstance(MACD_BLOQUEAR_ATIVOS, set) and ativo in MACD_BLOQUEAR_ATIVOS)
        )
        if _bloquear_macd:
            _ind_macd = ind_macd if ind_macd is not None else self.indicador_direcao(ativo, janela[-JANELA_AGRESSAO_TICKS:])
            _hist_macd = float(_ind_macd.get("hist") or 0.0)
            if (lado_efetivo == "COMPRA" and _hist_macd <= 0.0) or (lado_efetivo == "VENDA" and _hist_macd >= 0.0):
                return None

        tendencia = self.tendencia_m1(ativo) or (
            regime if regime in REGIMES_SEM_ABSORCAO else self.regime_local(janela, ativo)
        )
        if tendencia == "TENDENCIA_ALTA" and lado == "VENDA":
            return None
        if tendencia == "TENDENCIA_BAIXA" and lado == "COMPRA":
            return None

        preco_atual = float(janela[-1].get("last") or 0.0)
        ctx = self.contexto_estrutural(ativo, preco_atual)
        spread_bps = float(dados.get("spread_bps") or 0.0)
        # Score deve medir o lado que sera executado (EXECUTOR_INVERTER_ATIVOS).
        confirmacao = self._confirmacao_preco(janela, lado_efetivo)
        corr_b3 = self.correlacao_inversa_b3(ativo, lado)
        if corr_b3.get("bloquear"):
            return None

        score, score_det = self._calcular_score_sinal(
            lado=lado_efetivo,
            vol_ratio=vol_ratio,
            imbalance_medio=imbalance_medio,
            liquida=liquida,
            sem_book=sem_book,
            tendencia_m1=tendencia,
            ctx=ctx,
            spread_bps=spread_bps,
            confirmacao=confirmacao,
        )
        ajuste_corr = float(corr_b3.get("ajuste_score") or 0.0)
        if ajuste_corr != 0.0:
            score = round(max(0.0, min(100.0, score + ajuste_corr)), 1)
            score_det["correlacao_b3"] = round(ajuste_corr, 1)

        if SCORE_MINIMO_SINAL > 0 and score < SCORE_MINIMO_SINAL:
            return None

        return {
            "lado": lado,
            "score": score,
            "score_detalhe": score_det,
            "vol_ratio": vol_ratio,
            "volume_agredido": agressao_total,
            "delta": delta,
            "imbalance": imbalance,
            "imbalance_medio": imbalance_medio,
            "amplitude_bps": dados["amplitude_bps"],
            "spread_bps": spread_bps,
            "confirmacao_preco": confirmacao,
            "sem_book": sem_book,
            "tendencia_m1": tendencia,
            "tendencia_m5": ctx.get("tendencia_m5"),
            "atr_m1_bps": ctx.get("atr_m1_bps"),
            "atr_ratio": ctx.get("atr_ratio"),
            "vwap": ctx.get("vwap"),
            "dist_vwap_bps": ctx.get("dist_vwap_bps"),
            "vwap_z": ctx.get("vwap_z"),
            "pos_faixa_60m": ctx.get("pos_faixa_60m"),
            "corr_b3_par": corr_b3.get("par"),
            "corr_b3_status": corr_b3.get("status"),
            "corr_b3_var_bps": corr_b3.get("var_bps"),
            "corr_b3_delta_liq": corr_b3.get("delta_liq"),
            "corr_b3_ajuste": ajuste_corr,
        }

    # ------------------------------------------------------------ telemetria
    async def _processar_linha(self, linha: bytes) -> None:
        texto = linha.decode("utf-8", "replace").strip()
        if not texto:
            return
        try:
            dados = json.loads(texto)
            if dados.get("tipo") == "execucao":
                await self.redis.publish(CANAL_EXECUCAO, json.dumps(dados))
                logger.info("execucao MT5: %s", dados)
                return
            simbolo = str(dados.get("ativo") or "").strip().upper() or "DESCONHECIDO"
            ativo = canonizar_ativo(simbolo)
            if ativo in ATIVOS_IGNORADOS or simbolo in ATIVOS_IGNORADOS:
                return
            self.simbolos[ativo] = simbolo
            vol_tick_norm = self._normalizar_vol_tick(ativo, dados)
            snapshot = {
                "ativo": ativo,
                "ts_unix": int(dados.get("ts") or 0),
                "point": float(dados.get("point") or 0.0),
                "last": float(dados.get("last") or 0.0),
                "vol": vol_tick_norm,
                "flags": int(dados.get("flags") or 0),
                "bid": float(dados.get("bid") or 0.0),
                "ask": float(dados.get("ask") or 0.0),
                "book_bid": float(dados.get("book_bid") or 0.0),
                "book_ask": float(dados.get("book_ask") or 0.0),
                "bar1m": dados.get("bar1m"),
                "bar1m_prev": dados.get("bar1m_prev"),
                "conta": dados.get("conta"),
                "conta_modo": dados.get("conta_modo"),
            }
        except (json.JSONDecodeError, TypeError, ValueError) as exc:
            agora_aviso = time.monotonic()
            if agora_aviso - getattr(self, "_ultimo_aviso_invalido", 0.0) >= 5.0:
                self._ultimo_aviso_invalido = agora_aviso
                logger.warning("snapshot invalido (%s): %s", exc, texto[:120])
            return

        janela = self.janela_de(ativo)
        janela.append(snapshot)
        self._atualizar_vela_m1(ativo, snapshot.get("bar1m_prev"))
        self._atualizar_vela_m1(ativo, snapshot.get("bar1m"))

        agora = time.monotonic()
        if agora - self._ultima_telemetria.get(ativo, 0.0) < THROTTLE_TELEMETRIA_S:
            return
        self._ultima_telemetria[ativo] = agora

        configuracao = await self.ler_configuracao()
        estado_ia = await self.ler_estado_ia()
        regime = estado_ia.get("regime")
        robo_ativo = bool(configuracao.get("robo_ativo", configuracao.get("operar", False)))
        ativos_autorizados = self.ativos_autorizados(configuracao)
        pausados = await self.ler_controle()
        pausado = ativo in pausados
        # Cripto negocia 24h; os demais seguem a janela da B3.
        ignorar_horario = os.getenv("PONTE_IGNORAR_HORARIO", "").lower() in {"1", "true", "sim", "yes"}
        dentro = True if (mercado_24h(ativo) or ignorar_horario) else dentro_do_horario_b3()
        await self.ler_config_renko()
        brick_ativo = self._brick_para_ativo(ativo, float(snapshot.get("last") or 0.0))
        renko_idx = self._atualizar_renko_macd(ativo, float(snapshot.get("last") or 0.0), brick_ativo)
        _perfil_pub = self._perfil_telemetria(ativo, list(janela))
        _recente = list(janela)[-int(_perfil_pub["janela_agressao_ticks"]):]
        _ind = self.indicador_direcao(ativo, _recente)

        payload = {
            "ts": datetime.now(TZ_B3).isoformat(),
            "ts_unix": snapshot.get("ts_unix") or int(time.time()),
            "ativo": ativo,
            "ticks_por_seg": _perfil_pub["ticks_por_seg"],
            "janela_agressao_ticks": _perfil_pub["janela_agressao_ticks"],
            "simbodo": simbolo,
            "simbolo": simbolo,
            "mercado_24h": mercado_24h(ativo),
            "book_disponivel": self.book_disponivel(list(janela)),
            "book_util": self.book_util(list(janela)),
            "point": snapshot["point"],
            "last": snapshot["last"],
            "bar1m": snapshot.get("bar1m"),
            "bar1m_prev": snapshot.get("bar1m_prev"),
            "conta": snapshot.get("conta"),
            "conta_modo": snapshot.get("conta_modo"),
            "bid": snapshot["bid"],
            "ask": snapshot["ask"],
            "vol": snapshot["vol"],
            "flags": snapshot["flags"],
            "regime": regime,
            "regime_local": self.tendencia_m1(ativo) or self.regime_local(list(janela)),
            "multiplicador_mao": estado_ia.get("multiplicador_mao"),
            "motivo": estado_ia.get("motivo"),
            "robo_ativo": robo_ativo,
            "ativos_autorizados": sorted(ativos_autorizados),
            "dentro_horario": dentro,
            "bloqueado_por_comando": self.bloqueado_por_comando,
            "pausado_por_operador": pausado,
            "pode_operar": bool(
                dentro
                and robo_ativo
                and not self.bloqueado_por_comando
                and not pausado
                and ativo in ativos_autorizados
            ),
            "janela_ticks": len(janela),
            "estrutura": self.contexto_estrutural(ativo, snapshot["last"]),
            "absorcao": self.detectar_absorcao(regime, ativo, _ind),
            "exaustao": self.detectar_exaustao(regime, ativo),
        }
        payload.update(self.metricas(list(janela)))
        payload["macd"] = _ind["macd"]
        payload["macd_sinal"] = _ind["sinal"]
        payload["direcao_macd"] = _ind["hist"]
        payload["renko_tijolo_idx"] = renko_idx
        payload["renko_brick"] = brick_ativo

        # F0 sombra: MACD por tick paralelo ao M1, somente observacao.
        if MACD_SHADOW_TICKS:
            try:
                sombra = await self._macd_shadow_alimentar(
                    ativo, snapshot, float(_ind.get("hist") or 0.0)
                )
                payload["macd_tick"] = sombra["tick"]
                payload["macd_comparacao"] = sombra["comparacao"]
            except Exception as exc:
                logger.debug("macd shadow indisponivel para %s: %s", ativo, exc)

        # Carimbo do servidor: o painel usa isto como frescor do dado.
        payload["recebido_em"] = datetime.now(timezone.utc).isoformat()
        # Publicacao em lote fica na tarefa publicar_telemetria: o laco de
        # leitura nao espera o Redis e continua lendo os arquivos do EA.
        self._fila_pub[ativo] = json.dumps(payload)
        self._publicar_evento.set()
        if agora - self._ultimo_log.get(ativo, 0.0) >= INTERVALO_LOG_ATIVO_S:
            self._ultimo_log[ativo] = agora
            logger.info(
                "ativo=%s last=%.2f delta=%.0f imbalance=%.2f regime=%s absorcao=%s pode_operar=%s",
                payload["ativo"],
                payload["last"],
                payload["delta"],
                payload["imbalance"],
                payload["regime"],
                payload["absorcao"]["lado"] if payload["absorcao"] else "-",
                payload["pode_operar"],
            )

    # ------------------------------------------------------------------ TCP
    async def _atender_ea(
        self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter
    ) -> None:
        """Cada EA (grafico) abre a propria conexao; todas sao atendidas."""
        peer = writer.get_extra_info("peername")
        self.escritores.add(writer)
        logger.info("EA conectado de %s (%d conexao(oes))", peer, len(self.escritores))
        try:
            while True:
                linha = await reader.readline()
                if not linha:
                    logger.warning("EA %s encerrou a conexao", peer)
                    break
                await self._processar_linha(linha)
        except (OSError, ConnectionError) as exc:
            logger.warning("conexao com o EA %s caiu: %s", peer, exc)
        finally:
            self.escritores.discard(writer)
            writer.close()
            try:
                await writer.wait_closed()
            except (OSError, Exception):
                pass
            logger.info("EA desconectado (%s); %d conectado(s)", peer, len(self.escritores))

    # ------------------------------------------------------------- arquivos
    async def escutar_arquivos(self) -> None:
        """Le ponte_tele_<ativo>.json gravados pelo EA (fallback sem socket)."""
        if not os.path.isdir(DIR_MT5_ARQUIVOS):
            logger.warning("pasta de arquivos do MT5 nao encontrada: %s", DIR_MT5_ARQUIVOS)
        logger.info("escutando arquivos do EA em %s", DIR_MT5_ARQUIVOS)
        ultimo_relatorio = time.monotonic()
        mudancas_vistas = 0
        while True:
            if time.monotonic() - ultimo_relatorio >= 10.0:
                logger.info(
                    "ritmo de leitura: %d mudancas em 10 s (%.1f/s)",
                    mudancas_vistas,
                    mudancas_vistas / 10.0,
                )
                ultimo_relatorio = time.monotonic()
                mudancas_vistas = 0
            try:
                nomes = [
                    nome
                    for nome in os.listdir(DIR_MT5_ARQUIVOS)
                    if nome.startswith(PREFIXO_TELE) and nome.endswith(".json")
                ]
            except OSError as exc:
                logger.warning("nao consegui listar %s: %s", DIR_MT5_ARQUIVOS, exc)
                await asyncio.sleep(1.0)
                continue

            for nome in nomes:
                caminho = os.path.join(DIR_MT5_ARQUIVOS, nome)
                try:
                    estado = os.stat(caminho)
                except OSError:
                    continue
                assinatura = (estado.st_mtime_ns, estado.st_size)
                if self._assinaturas.get(nome) == assinatura:
                    continue
                try:
                    with open(caminho, "r", encoding="utf-8", errors="replace") as arquivo:
                        conteudo = arquivo.read()
                except OSError:
                    continue
                if not conteudo.strip():
                    continue
                self._assinaturas[nome] = assinatura
                mudancas_vistas += 1
                self._ativos_arquivo.add(nome[len(PREFIXO_TELE) : -len(".json")])
                await self._processar_linha(conteudo.encode("utf-8"))

            await asyncio.sleep(INTERVALO_ARQUIVO_S)

    async def publicar_telemetria(self) -> None:
        """Publica os payloads pendentes: publish + hset na mesma ida ao Redis."""
        while True:
            await self._publicar_evento.wait()
            self._publicar_evento.clear()
            # Pequena espera para juntar os outros ativos no mesmo lote.
            await asyncio.sleep(0.02)
            lote = self._fila_pub
            self._fila_pub = {}
            if not lote:
                continue
            try:
                pipe = self.redis.pipeline()
                for ativo, serializado in lote.items():
                    pipe.publish(CANAL_TELEMETRIA, serializado)
                    pipe.hset(CHAVE_ESTADO_TELEMETRIA, ativo, serializado)
                await pipe.execute()
            except Exception as exc:
                logger.warning("falha ao publicar telemetria: %s", exc)
                await asyncio.sleep(0.2)

    async def escutar_eas(self) -> None:
        """O MQL5 so tem socket cliente, entao o listener TCP fica aqui."""
        servidor = await asyncio.start_server(
            self._atender_ea, HOST_EA, PORTA_EA, reuse_address=True
        )
        enderecos = ", ".join(str(sock.getsockname()) for sock in servidor.sockets)
        logger.info("escutando EAs em %s", enderecos)
        async with servidor:
            await servidor.serve_forever()


def _mascarar_url(url: str) -> str:
    if "://" not in url or "@" not in url:
        return url
    esq, dir_ = url.split("@", 1)
    esquema, cred = esq.split("://", 1)
    return f"{esquema}://{cred.split(':', 1)[0]}:***@{dir_}" if ":" in cred else f"{esquema}://***@{dir_}"


async def main() -> None:
    ponte = PonteMacOS()
    await ponte.redis.ping()
    logger.info("Redis conectado em %s", _mascarar_url(url_redis()))
    await ponte.semear_velas_m1()
    await asyncio.gather(
        ponte.escutar_eas(),
        ponte.escutar_arquivos(),
        ponte.escutar_comandos(),
        ponte.publicar_telemetria(),
    )


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("encerrado")
