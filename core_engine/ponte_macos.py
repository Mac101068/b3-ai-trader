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
CANAL_TELEMETRIA = os.getenv("REDIS_CANAL_TELEMETRIA", "b3:canal:telemetria")
CANAL_COMANDOS = os.getenv("REDIS_CANAL_COMANDOS", "b3:canal:comandos")
CANAL_EXECUCAO = os.getenv("REDIS_CANAL_EXECUCAO", "b3:canal:execucao")

# Bits do campo "flags" do snapshot (ver PonteMacB3.mq5).
FLAG_TICK = 1
FLAG_BOOK = 2
FLAG_AGRESSAO_COMPRA = 32
FLAG_AGRESSAO_VENDA = 64

JANELA_TICKS = 150
# Tempo minimo entre publicacoes por ativo (segundos). 0.1 = ate 10 leituras/s.
THROTTLE_TELEMETRIA_S = float(os.getenv("PONTE_THROTTLE_TELEMETRIA_S", "0.05"))
INTERVALO_LOG_ATIVO_S = 1.0
CACHE_CONFIG_S = 1.0

# Parametros do detector de absorcao/exaustao.
MIN_TICKS_ABSORCAO = 10
JANELA_AGRESSAO_TICKS = 30        # ticks recentes onde o fluxo agressivo e medido
LIMIAR_VOLUME_AGREDIDO = float(os.getenv("PONTE_LIMIAR_VOLUME_AGREDIDO", "1.30"))  # vezes o volume agredido medio por tick da janela
LIMIAR_AMPLITUDE_BPS = float(os.getenv("PONTE_LIMIAR_AMPLITUDE_BPS", "10.0"))        # amplitude maxima de preco na janela
LIMIAR_TENDENCIA_M1_BPS = float(os.getenv("PONTE_LIMIAR_TENDENCIA_M1_BPS", "3.0"))   # desvio EMA20 vs EMA60 (M1) para definir tendencia
ATIVOS_ALTA_VOL = {"XAUUSD", "BTCUSD", "USTEC", "US500"}
LIMIAR_DEFESA_BOOK = 0.20         # imbalance minimo indicando defesa passiva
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
        # Historico de fechamentos M1 por ativo ({ts_vela: close}) para tendencia EMA20/60.
        self._velas_m1: Dict[str, Dict[int, float]] = {}

    async def semear_velas_m1(self) -> None:
        """Carrega velas M1 ja salvas no Redis (b3:historico:velas1m:*) para EMA20/60 imediata."""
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
                for v in velas[-240:]:
                    if isinstance(v, dict):
                        ts = int(v.get("t") or v.get("time") or 0)
                        c = float(v.get("c") or v.get("close") or 0.0)
                        if ts > 0 and c > 0:
                            mapa[ts] = c
                if mapa:
                    semeados += 1
        except Exception as exc:
            logger.warning("nao consegui semear velas M1 do Redis: %s", exc)
        logger.info("tendencia M1 semeada para %d ativo(s)", semeados)

    def _atualizar_vela_m1(self, ativo: str, bar: Any) -> None:
        if not isinstance(bar, dict):
            return
        try:
            ts = int(bar.get("t") or bar.get("time") or 0)
            c = float(bar.get("c") or bar.get("close") or 0.0)
        except (TypeError, ValueError):
            return
        if ts <= 0 or c <= 0:
            return
        mapa = self._velas_m1.setdefault(ativo, {})
        mapa[ts] = c
        if len(mapa) > 260:
            cortar = sorted(mapa.keys())[:-240]
            for k in cortar:
                mapa.pop(k, None)

    def tendencia_m1(self, ativo: str) -> Optional[str]:
        """Calcula tendencia estrutural real (EMA20 vs EMA60 em M1)."""
        mapa = self._velas_m1.get(ativo)
        if not mapa or len(mapa) < 60:
            return None
        closes = [mapa[t] for t in sorted(mapa.keys())[-180:]]
        ema20 = closes[0]
        ema60 = closes[0]
        k20 = 2.0 / 21.0
        k60 = 2.0 / 61.0
        for c in closes[1:]:
            ema20 = c * k20 + ema20 * (1.0 - k20)
            ema60 = c * k60 + ema60 * (1.0 - k60)
        ultimo = closes[-1]
        if ultimo <= 0:
            return None
        desvio_bps = (ema20 - ema60) / ultimo * 10000.0
        limiar = LIMIAR_TENDENCIA_M1_BPS * (2.0 if ativo in ATIVOS_ALTA_VOL else 1.0)
        if desvio_bps >= limiar:
            return "TENDENCIA_ALTA"
        if desvio_bps <= -limiar:
            return "TENDENCIA_BAIXA"
        return "LATERAL"

    def janela_de(self, ativo: str) -> Deque[Dict[str, Any]]:
        """Janela circular do ativo, criada sob demanda."""
        if ativo not in self.janelas:
            self.janelas[ativo] = deque(maxlen=JANELA_TICKS)
        return self.janelas[ativo]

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
        bruto = await self.redis.get(chave)
        if bruto is None:
            return {}
        try:
            dados = json.loads(bruto)
        except json.JSONDecodeError:
            logger.warning("valor invalido em %s", chave)
            return {}
        return dados if isinstance(dados, dict) else {}

    async def ler_configuracao(self) -> Dict[str, Any]:
        self._config = await self._ler_cache(CHAVE_CONFIG_RISCO, self._config, self._config_ts)
        self._config_ts = time.monotonic()
        return self._config

    async def ler_controle(self) -> "set[str]":
        """Ativos pausados pelo operador (cache curto)."""
        agora = time.monotonic()
        if self._controle_ts and agora - self._controle_ts < CACHE_CONFIG_S:
            return self._pausados
        self._controle_ts = agora
        try:
            bruto = await self.redis.hgetall(CHAVE_CONTROLE_ATIVOS)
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
            await self._enviar_aos_eas("ZERAR")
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
                if self._escrever_comando_arquivo(simbolo, "ZERAR"):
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
        preco_medio = _media(precos)
        amplitude_bps = (
            (max(precos) - min(precos)) / preco_medio * 10000.0 if precos and preco_medio else 0.0
        )
        return {
            "agressao_compra": volume_compra,
            "agressao_venda": volume_venda,
            "delta": volume_compra - volume_venda,
            "imbalance": imbalance,
            "amplitude_bps": amplitude_bps,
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

    @staticmethod
    def regime_local(janela: List[Dict[str, Any]]) -> Optional[str]:
        """Tendencia medida pelos ultimos ticks (usada se a IA estiver vazia).

        Compara o preco medio do inicio e do fim da janela curta: deslocamento
        acima de ``LIMIAR_TENDENCIA_BPS`` define a tendencia; abaixo disso o
        mercado fica lateral, que libera a absorcao.
        """
        if len(janela) < JANELA_TENDENCIA_TICKS:
            return None
        recorte = janela[-JANELA_TENDENCIA_TICKS:]
        meios = [
            (float(s.get("bid") or 0.0) + float(s.get("ask") or 0.0)) / 2
            for s in recorte
            if float(s.get("bid") or 0.0) > 0 and float(s.get("ask") or 0.0) > 0
        ]
        if len(meios) < JANELA_TENDENCIA_TICKS:
            return None
        inicio = _media(meios[: JANELA_TENDENCIA_TICKS // 3])
        fim = _media(meios[-JANELA_TENDENCIA_TICKS // 3 :])
        if inicio <= 0:
            return None
        deslocamento_bps = (fim - inicio) / inicio * 10000.0
        if deslocamento_bps >= LIMIAR_TENDENCIA_BPS:
            return "TENDENCIA_ALTA"
        if deslocamento_bps <= -LIMIAR_TENDENCIA_BPS:
            return "TENDENCIA_BAIXA"
        return "LATERAL"

    def detectar_absorcao(self, regime: Optional[str], ativo: str) -> Optional[Dict[str, Any]]:
        """Absorcao/exaustao: volume agredido alto, preco travado e filtro de tendencia M1."""
        if regime == "BLOQUEADO":
            return None
        janela = list(self.janelas.get(ativo, ()))
        if len(janela) < MIN_TICKS_ABSORCAO:
            return None

        dados = self.metricas(janela)
        recente = janela[-JANELA_AGRESSAO_TICKS:]
        dados_recentes = self.metricas(recente)
        agressao_total = dados["agressao_compra"] + dados["agressao_venda"]
        agressao_recente = dados_recentes["agressao_compra"] + dados_recentes["agressao_venda"]
        referencia = agressao_total / len(janela) * len(recente)
        if referencia <= 0 or agressao_recente < LIMIAR_VOLUME_AGREDIDO * referencia:
            return None
        dados = dados_recentes
        limiar_amp = LIMIAR_AMPLITUDE_BPS * (2.0 if ativo in ATIVOS_ALTA_VOL else 1.0)
        if dados["amplitude_bps"] > limiar_amp:
            return None

        delta = dados["delta"]
        imbalance = dados["imbalance"]
        sem_book = not self.book_util(janela)
        if sem_book:
            # Sem book nao da para medir defesa passiva: no modo reversao
            # (padrao), agressao alta com preco travado indica absorcao pelo
            # lado passivo oposto; no modo tendencia, segue o agressor.
            if not ABSORCAO_SEM_BOOK:
                return None
            agressao = dados["agressao_compra"] + dados["agressao_venda"]
            liquida = abs(delta) / agressao if agressao > 0 else 0.0
            if liquida < LIMIAR_AGRESSAO_LIQUIDA or delta == 0:
                return None
            if ABSORCAO_SEM_BOOK_MODO == "tendencia":
                lado = "COMPRA" if delta > 0 else "VENDA"
            else:
                lado = "VENDA" if delta > 0 else "COMPRA"
        elif delta > 0 and imbalance <= -LIMIAR_DEFESA_BOOK:
            lado = "COMPRA"  # compradores agridem, vendedores defendem o ask
        elif delta < 0 and imbalance >= LIMIAR_DEFESA_BOOK:
            lado = "VENDA"   # vendedores agridem, compradores defendem o bid
        else:
            return None

        # Nao entra contra tendencia clara: prioriza EMA20/EMA60 em M1 (1 hora),
        # caindo para regime da IA ou janela curta de ticks se ainda nao houver M1.
        tendencia = self.tendencia_m1(ativo) or (
            regime if regime in REGIMES_SEM_ABSORCAO else self.regime_local(janela)
        )
        if tendencia == "TENDENCIA_ALTA" and lado == "VENDA":
            return None
        if tendencia == "TENDENCIA_BAIXA" and lado == "COMPRA":
            return None

        return {
            "lado": lado,
            "volume_agredido": agressao_total,
            "delta": delta,
            "imbalance": imbalance,
            "amplitude_bps": dados["amplitude_bps"],
            "sem_book": sem_book,
            "tendencia_m1": tendencia,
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
            snapshot = {
                "ativo": ativo,
                "ts_unix": int(dados.get("ts") or 0),
                "point": float(dados.get("point") or 0.0),
                "last": float(dados.get("last") or 0.0),
                "vol": float(dados.get("vol") or 0.0),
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

        payload = {
            "ts": datetime.now(TZ_B3).isoformat(),
            "ts_unix": snapshot.get("ts_unix") or int(time.time()),
            "ativo": ativo,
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
            "absorcao": self.detectar_absorcao(regime, ativo),
        }
        payload.update(self.metricas(list(janela)))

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
        self.bloqueado_por_comando = False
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
