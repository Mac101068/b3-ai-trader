#!/usr/bin/env python3
"""Camada de execucao SIMULADA - abre e resolve ordens sem tocar no MT5.

Consome ``b3:canal:telemetria`` (publicado por ``ponte_macos.py``) e, na
borda de subida de uma absorcao/exaustao, decide se entra:

  * somente com ``pode_operar = true`` (horario B3 + ``robo_ativo`` +
    ativo autorizado + sem bloqueio por comando);
  * no maximo uma posicao simulada aberta por ativo;
  * respeitando um cooldown por ativo desde a ultima entrada.

Nenhuma ordem sai daqui: este processo NAO escreve arquivo de comando do
EA nem abre socket. Ele simula entrada no ``ask`` (compra) ou no ``bid``
(venda), acompanha os ticks seguintes e fecha no nivel do alvo/stop (ou no
ultimo preco, no timeout), tudo em bps para funcionar igual em USTEC e
em USDBRL. Assim o pnl por operacao e sempre +GAIN_BPS ou -STOP_BPS e a
taxa de acerto mede o sinal, nao o tamanho do candle.

Cada decisao (entrada ou recusa) vai para o log, para o Redis
(``b3:executor:decisoes``) e cada resultado atualiza
``b3:executor:simulado``, de onde sai a taxa de acerto.

Uso:
    .venv/bin/python core_engine/executor.py
    .venv/bin/python core_engine/executor.py --resumo

Variaveis de ambiente:
    REDIS_URL                 padrao redis://127.0.0.1:6379/0
    EXECUTOR_COOLDOWN_S       padrao 120 (entre entradas do mesmo ativo)
    EXECUTOR_STOP_BPS         padrao 20 (distancia do stop, em bps)
    EXECUTOR_GAIN_BPS         padrao 30 (distancia do alvo, em bps)
    EXECUTOR_STOP_BPS_CAMBIO  padrao 4 (stop dos ativos de cambio)
    EXECUTOR_GAIN_BPS_CAMBIO  padrao 6 (alvo dos ativos de cambio)
    EXECUTOR_TRAILING_ATIVACAO padrao 0.5 (fracao do alvo que liga o trailing)
    EXECUTOR_TRAILING_DISTANCIA padrao 0.5 (fracao do alvo atras do melhor preco)
    EXECUTOR_TIMEOUT_S        padrao 600 (tempo maximo na posicao)
    EXECUTOR_SLIPPAGE_BPS     padrao 0.3 (perda fixa em toda saida a mercado)
    EXECUTOR_DIR_CAMINHOS     padrao dados/caminhos (onde o caminho de preco
                              de cada sinal e gravado, um JSON por sinal)
    EXECUTOR_CAMINHO_JANELA_S padrao 600 (quanto tempo o caminho cobre desde o
                              sinal; continua depois da saida da posicao)
    EXECUTOR_CAMINHO_MAX_RASTREADORES padrao 4 (caminhos simultaneos por ativo;
                              o caminho da posicao real nunca e negado: se faltar
                              espaco, sai o caminho de recusa mais antigo)
    EXECUTOR_ATIVOS           opcional, lista separada por virgula
    EXECUTOR_ATIVOS_SEM_MT5   padrao BTCUSD: ativos que existem so na
                              telemetria (injetor) e NAO tem simbolo nem EA
                              no MT5. Nunca escrevem ponte_cmd_<ativo>.txt
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import os
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any, Dict, Optional

import redis.asyncio as aioredis
from dotenv import load_dotenv

load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [executor] %(message)s")
logger = logging.getLogger("executor_simulado")

CANAL_TELEMETRIA = "b3:canal:telemetria"
CANAL_EXECUCAO = "b3:canal:execucao"
CHAVE_ESTATISTICAS = "b3:executor:simulado"
CHAVE_DECISOES = "b3:executor:decisoes"
# Historico por ativo: a lista global guarda so as 500 ultimas e um ativo 24h
# (BTCUSD) empurra os demais para fora. Aqui cada ativo tem as suas 500.
CHAVE_DECISOES_ATIVO = "b3:executor:decisoes:ativo:"
CHAVE_ABERTAS = "b3:executor:abertas"
CHAVE_RASTREADORES = "b3:executor:rastreadores"

MAX_DECISOES = 500
INTERVALO_VARREDURA_S = 1.0
# Recusa por cooldown/posicao aberta pode se repetir a cada tick: loga no maximo 1x.
INTERVALO_LOG_IGNORADO_S = 10.0

COOLDOWN_S = float(os.getenv("EXECUTOR_COOLDOWN_S", "120"))
STOP_BPS = float(os.getenv("EXECUTOR_STOP_BPS", "20"))
GAIN_BPS = float(os.getenv("EXECUTOR_GAIN_BPS", "30"))

# Cambio anda pouco: 20/30 bps quase nunca sao tocados e toda posicao expirava
# pelo tempo. Nestes ativos o stop e o alvo sao menores e proporcionais ao
# movimento tipico do par, para a taxa de acerto ficar mensuravel.
ATIVOS_CAMBIO = {
    ativo.strip().upper()
    for ativo in os.getenv(
        "EXECUTOR_ATIVOS_CAMBIO",
        "USDJPY,AUDJPY,CADJPY,HKDJPY,NZDJPY,SGDJPY,USDBRL,EURUSD,GBPUSD",
    ).split(",")
    if ativo.strip()
}
STOP_BPS_CAMBIO = float(os.getenv("EXECUTOR_STOP_BPS_CAMBIO", "4"))
GAIN_BPS_CAMBIO = float(os.getenv("EXECUTOR_GAIN_BPS_CAMBIO", "6"))

# Trailing stop: quando o lucro chega a 50% do alvo, o stop sobe para 50% do
# alvo atras do melhor preco. Assim uma operacao que ja estava no lucro nao
# fecha no negativo. Zero desliga.
TRAILING_ATIVACAO = float(os.getenv("EXECUTOR_TRAILING_ATIVACAO", "0.5"))
TRAILING_DISTANCIA = float(os.getenv("EXECUTOR_TRAILING_DISTANCIA", "0.5"))
TIMEOUT_S = float(os.getenv("EXECUTOR_TIMEOUT_S", "600"))

# Custo que a simulacao antes ignorava: a entrada paga o ask (compra) ou recebe
# o bid (venda), entao a saida tem de ser no lado oposto. Alem disso toda saida
# a mercado perde um slippage fixo, em bps, contra a posicao. O alvo e ordem
# limitada e fecha no proprio nivel (sem slippage).
SLIPPAGE_BPS = float(os.getenv("EXECUTOR_SLIPPAGE_BPS", "0.3"))

# Caminho de preco: um ponto por mudanca relevante (ou por segundo, no maximo),
# gravado em JSON no fim da operacao para testar saidas offline.
DIR_CAMINHOS = os.getenv(
    "EXECUTOR_DIR_CAMINHOS",
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "dados", "caminhos"),
)
CAMINHO_DELTA_BPS = float(os.getenv("EXECUTOR_CAMINHO_DELTA_BPS", "0.1"))
CAMINHO_INTERVALO_MS = int(os.getenv("EXECUTOR_CAMINHO_INTERVALO_MS", "1000"))
CAMINHO_MAX_PONTOS = int(os.getenv("EXECUTOR_CAMINHO_MAX_PONTOS", "20000"))
# O caminho cobre uma janela fixa desde o sinal (padrao: o timeout da posicao),
# mesmo depois de a posicao fechar. Antes ele terminava junto com a saida, entao
# stop largo ou alvo distante nunca apareciam no arquivo e o replay comparava
# regras empatadas.
CAMINHO_JANELA_S = float(os.getenv("EXECUTOR_CAMINHO_JANELA_S", str(TIMEOUT_S)))
CAMINHO_MAX_RASTREADORES = int(os.getenv("EXECUTOR_CAMINHO_MAX_RASTREADORES", "4"))
# Sinal recusado pode se repetir a cada tick: grava no maximo 1 caminho por
# motivo a cada minuto, por ativo.
CAMINHO_RECUSA_INTERVALO_S = 60.0
ATIVOS = {a.strip().upper() for a in os.getenv("EXECUTOR_ATIVOS", "").split(",") if a.strip()}

# Envio real para o MT5 (arquivo de comando do EA).
ENVIAR_MT5 = os.getenv("EXECUTOR_ENVIAR_MT5", "0").lower() not in {"0", "false", "nao", "no"}
LOTE_MT5 = float(os.getenv("EXECUTOR_LOTE_MT5", "1.0"))
DIR_MT5_ARQUIVOS = os.getenv(
    "PONTE_DIR_MT5",
    os.path.expanduser(
        "~/Library/Application Support/net.metaquotes.wine.metatrader5"
        "/drive_c/Program Files/MetaTrader 5/MQL5/Files"
    ),
)
# Ativos que NAO existem no MT5: entram na telemetria (injetor Binance), mas o
# servidor demo nao tem o simbolo e nao ha grafico com o EA. Sem EA ninguem le
# ponte_cmd_<ativo>.txt, entao o arquivo ficava parado na pasta. Estes ativos
# seguem no modo simulado e nunca geram arquivo de ordem.
# Para desligar a trava: EXECUTOR_ATIVOS_SEM_MT5=nenhum
ATIVOS_SEM_MT5 = {
    ativo.strip().upper()
    for ativo in os.getenv("EXECUTOR_ATIVOS_SEM_MT5", "BTCUSD").split(",")
    if ativo.strip() and ativo.strip().lower() not in {"nenhum", "none"}
}

# Tamanho do point por ativo (fallback quando o EA nao publicar "point").
POINTS_POR_ATIVO = {
    "USTEC": 0.1,
    "USDBRL": 0.0001,
    "BTCUSD": 0.01,
    # Pares com iene: 3 digitos, point 0.001.
    "USDJPY": 0.001,
    "AUDJPY": 0.001,
    "CADJPY": 0.001,
    "HKDJPY": 0.001,
    "NZDJPY": 0.001,
    "SGDJPY": 0.001,
}


def _parametros_do_ativo(ativo: str) -> tuple[float, float]:
    """Devolve (stop_bps, alvo_bps) conforme a volatilidade da classe."""
    if (ativo or "").strip().upper() in ATIVOS_CAMBIO:
        return STOP_BPS_CAMBIO, GAIN_BPS_CAMBIO
    return STOP_BPS, GAIN_BPS


def _enviar_zerar_mt5(simbodo: str) -> bool:
    """Fecha no MT5 a posicao do simbolo (usado quando o trailing sai)."""
    simbolo_norm = (simbodo or "").strip().upper()
    if simbolo_norm in ATIVOS_SEM_MT5:
        return False
    nome = _nome_arquivo_ativo(simbodo)
    caminho = os.path.join(DIR_MT5_ARQUIVOS, f"ponte_cmd_{nome}.txt")
    temporario = caminho + ".tmp"
    try:
        os.makedirs(DIR_MT5_ARQUIVOS, exist_ok=True)
        with open(temporario, "w", encoding="utf-8") as arquivo:
            arquivo.write("ZERAR\n")
        os.replace(temporario, caminho)
        return True
    except OSError as exc:
        logger.error("falha ao gravar ZERAR em %s: %s", caminho, exc)
        return False


def _nome_arquivo_ativo(simbodo: str) -> str:
    """Replica SimbodoArquivo() do EA para montar ponte_cmd_<ativo>.txt."""
    s = (simbodo or "").strip()
    for caractere in (" ", ".", "#", "/", ","):
        s = s.replace(caractere, "_")
    return s


def _enviar_ordem_mt5(
    simbodo: str,
    lado: str,
    preco: float,
    stop_bps: float,
    gain_bps: float,
    point: float,
) -> bool:
    """Escreve ponte_cmd_<ativo>.txt no formato COMPRA|lotes|stop|gain."""
    simbolo_norm = (simbodo or "").strip().upper()
    if simbolo_norm in ATIVOS_SEM_MT5:
        logger.warning(
            "ordem para %s bloqueada: ativo nao existe no MT5; "
            "nenhum ponte_cmd_%s.txt foi escrito",
            simbolo_norm,
            _nome_arquivo_ativo(simbodo),
        )
        return False
    if point <= 0:
        point = POINTS_POR_ATIVO.get((simbodo or "").strip().upper(), 0.0)
    if point <= 0:
        logger.warning("sem point para %s; ordem nao enviada ao MT5", simbodo)
        return False
    stop_points = max(1, int(round(stop_bps * preco / 10000.0 / point)))
    gain_points = max(1, int(round(gain_bps * preco / 10000.0 / point)))
    acao = "COMPRA" if lado == "COMPRA" else "VENDA"
    comando = f"{acao}|{LOTE_MT5:g}|{stop_points}|{gain_points}"
    nome = _nome_arquivo_ativo(simbodo)
    caminho = os.path.join(DIR_MT5_ARQUIVOS, f"ponte_cmd_{nome}.txt")
    temporario = caminho + ".tmp"
    try:
        os.makedirs(DIR_MT5_ARQUIVOS, exist_ok=True)
        with open(temporario, "w", encoding="utf-8") as arquivo:
            arquivo.write(comando + "\n")
        os.replace(temporario, caminho)
    except OSError as exc:
        logger.error("falha ao gravar ordem em %s: %s", caminho, exc)
        return False
    logger.info(
        "-> MT5 %s %s: %s (stop=%d pts gain=%d pts point=%.8f)",
        simbodo,
        acao,
        comando,
        stop_points,
        gain_points,
        point,
    )
    return True


def url_redis() -> str:
    """URL do Redis; o nome ``redis`` do compose vira loopback fora do Docker."""
    url = os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0")
    if url.startswith("redis://redis:"):
        url = url.replace("redis://redis:", "redis://127.0.0.1:", 1)
    return url


def _agora() -> datetime:
    return datetime.now(timezone.utc)


@dataclass
class PosicaoSimulada:
    """Ordem simulada aberta, com os precos de saida ja calculados."""

    ativo: str
    lado: str
    preco_entrada: float
    stop: float
    alvo: float
    aberto_em: str
    aberto_monotonic: float
    delta: float
    imbalance: float
    regime: Optional[str]
    preco_ultimo: float
    # Extremos vistos desde a entrada: medem o quanto andou a favor (mfe) e
    # contra (mae), para separar a qualidade do sinal da escolha do stop.
    melhor_preco: Optional[float] = None
    pior_preco: Optional[float] = None
    trailing_ativo: bool = False
    # Caminho de preco que acompanha esta posicao (ver Rastreador).
    rastreador_id: Optional[str] = None

    def pnl_bps(self, preco: float) -> float:
        """Resultado em bps na direcao da posicao."""
        if self.preco_entrada <= 0:
            return 0.0
        bruto = (preco - self.preco_entrada) / self.preco_entrada * 10000.0
        return bruto if self.lado == "COMPRA" else -bruto


@dataclass
class Rastreador:
    """Caminho de preco de um sinal, gravado por uma janela fixa.

    Existe com posicao aberta ou sem ela (sinal recusado) e continua depois da
    saida da posicao. Assim o arquivo cobre a janela inteira e o replay pode
    testar stop largo, alvo distante ou saida mais tarde.
    """

    id: str
    ativo: str
    lado: str
    preco_entrada: float
    aberto_em: str
    aberto_monotonic: float
    janela_ms: int
    origem: str  # "entrada" (posicao) ou "recusado"
    motivo_recusa: Optional[str] = None
    motivo: Optional[str] = None
    preco_saida: Optional[float] = None
    pontos: list = field(default_factory=list)


def _bps(preco: float, bps: float) -> float:
    return preco * bps / 10000.0


def _preco_de_entrada(payload: Dict[str, Any], lado: str) -> float:
    """Preco que a posicao pagaria para entrar: ask na compra, bid na venda."""
    bid = float(payload.get("bid") or 0.0)
    ask = float(payload.get("ask") or 0.0)
    last = float(payload.get("last") or 0.0)
    return (ask or last) if lado == "COMPRA" else (bid or last)


def _preco_de_saida(payload: Dict[str, Any], lado: str) -> float:
    """Preco que a posicao recebe ao fechar: bid na compra, ask na venda."""
    bid = float(payload.get("bid") or 0.0)
    ask = float(payload.get("ask") or 0.0)
    last = float(payload.get("last") or 0.0)
    return (bid or last) if lado == "COMPRA" else (ask or last)


def _com_slippage(lado: str, preco: float) -> float:
    """Slippage fixo contra a posicao em saida a mercado."""
    if preco <= 0 or SLIPPAGE_BPS <= 0:
        return preco
    sinal = 1.0 if lado == "COMPRA" else -1.0
    return preco - sinal * _bps(preco, SLIPPAGE_BPS)


def _gravar_caminho(rastreador: Rastreador) -> Optional[str]:
    """Salva o caminho de preco de um sinal em JSON para teste offline."""
    pontos = list(rastreador.pontos)
    motivo = rastreador.motivo or "janela"
    carimbo = (
        str(rastreador.aberto_em)
        .replace("-", "")
        .replace(":", "")
        .replace(".", "")
        .replace("+", "_")
        .replace("T", "")
    )[:14]
    prefixo = "rec_" if rastreador.origem == "recusado" else ""
    nome = f"{rastreador.ativo}_{carimbo}_{prefixo}{motivo}.json"
    caminho_arquivo = os.path.join(DIR_CAMINHOS, nome)
    dados = {
        "ativo": rastreador.ativo,
        "lado": rastreador.lado,
        "preco_entrada": rastreador.preco_entrada,
        "aberto_em": rastreador.aberto_em,
        "fechado_em": _agora().isoformat(),
        "motivo": motivo,
        "origem": rastreador.origem,
        "motivo_recusa": rastreador.motivo_recusa,
        "preco_saida": round(rastreador.preco_saida, 5) if rastreador.preco_saida else None,
        "janela_ms": rastreador.janela_ms,
        "slippage_bps": SLIPPAGE_BPS,
        "pontos": pontos,
    }
    try:
        os.makedirs(DIR_CAMINHOS, exist_ok=True)
        temporario = caminho_arquivo + ".tmp"
        with open(temporario, "w", encoding="utf-8") as arquivo:
            json.dump(dados, arquivo, ensure_ascii=False)
        os.replace(temporario, caminho_arquivo)
        return caminho_arquivo
    except OSError as exc:
        logger.warning("nao consegui gravar o caminho em %s: %s", caminho_arquivo, exc)
        return None


class ExecutorSimulado:
    """Decide, registra e resolve ordens simuladas a partir da telemetria."""

    def __init__(self, redis: aioredis.Redis) -> None:
        self.redis = redis
        self.abertas: Dict[str, PosicaoSimulada] = {}
        # Caminhos de preco em andamento (com posicao ou de sinal recusado).
        self.rastreadores: Dict[str, Rastreador] = {}
        # Dois sinais podem chegar no mesmo milissegundo: o contador evita que
        # um caminho substitua o outro no dicionario.
        self._sequencia_caminho = 0
        self._ultimo_rastreado: Dict[tuple, float] = {}
        self.ultima_entrada: Dict[str, float] = {}
        # Borda de subida: so decide quando a absorcao aparece, nao a cada tick.
        self._em_absorcao: "set[str]" = set()
        # Ultima recusa logada por ativo: (chave, instante), evita spam no log.
        self._ultima_recusa: Dict[str, Any] = {}
        self.estatisticas: Dict[str, float] = {
            "entradas": 0.0,
            "acertos": 0.0,
            "erros": 0.0,
            "expirados": 0.0,
            "pnl_bps_total": 0.0,
            "pnl_bps_medio": 0.0,
        }

    # ------------------------------------------------------------------ estado
    async def carregar(self) -> None:
        """Recupera contadores e posicoes abertas de uma execucao anterior."""
        try:
            bruto = await self.redis.hgetall(CHAVE_ESTATISTICAS)
        except Exception as exc:  # nao impede o start
            logger.warning("nao consegui ler %s: %s", CHAVE_ESTATISTICAS, exc)
            bruto = {}
        for chave in list(self.estatisticas):
            if chave in bruto:
                try:
                    self.estatisticas[chave] = float(bruto[chave])
                except (TypeError, ValueError):
                    pass

        try:
            abertas = await self.redis.hgetall(CHAVE_ABERTAS)
        except Exception as exc:
            logger.warning("nao consegui ler %s: %s", CHAVE_ABERTAS, exc)
            abertas = {}
        for ativo, serializado in abertas.items():
            dados = self._decodificar(serializado)
            if not isinstance(dados, dict):
                continue
            try:
                self.abertas[ativo] = PosicaoSimulada(
                    ativo=dados["ativo"],
                    lado=dados["lado"],
                    preco_entrada=float(dados["preco_entrada"]),
                    stop=float(dados["stop"]),
                    alvo=float(dados["alvo"]),
                    aberto_em=str(dados["aberto_em"]),
                    aberto_monotonic=float(dados["aberto_monotonic"]),
                    delta=float(dados.get("delta") or 0.0),
                    imbalance=float(dados.get("imbalance") or 0.0),
                    regime=dados.get("regime"),
                    preco_ultimo=float(dados.get("preco_ultimo") or 0.0),
                    melhor_preco=float(dados["melhor_preco"]) if dados.get("melhor_preco") else None,
                    pior_preco=float(dados["pior_preco"]) if dados.get("pior_preco") else None,
                    trailing_ativo=bool(dados.get("trailing_ativo")),
                    rastreador_id=dados.get("rastreador_id"),
                )
            except (KeyError, TypeError, ValueError):
                logger.warning("posicao simulada invalida em %s: %s", ativo, serializado)

        try:
            brutos = await self.redis.hgetall(CHAVE_RASTREADORES)
        except Exception as exc:
            logger.warning("nao consegui ler %s: %s", CHAVE_RASTREADORES, exc)
            brutos = {}
        for identificador, serializado in brutos.items():
            dados = self._decodificar(serializado)
            if not isinstance(dados, dict):
                continue
            try:
                pontos = [[int(ms), float(preco)] for ms, preco in dados.get("pontos") or []]
                # O relogio monotonic zera a cada processo: recomeca a contagem
                # pelo que ja foi andado, para nao gravar ms errados.
                decorrido_s = (int(pontos[-1][0]) / 1000.0) if pontos else 0.0
                self.rastreadores[identificador] = Rastreador(
                    id=str(dados.get("id") or identificador),
                    ativo=str(dados["ativo"]),
                    lado=str(dados["lado"]),
                    preco_entrada=float(dados["preco_entrada"]),
                    aberto_em=str(dados["aberto_em"]),
                    aberto_monotonic=asyncio.get_running_loop().time() - decorrido_s,
                    janela_ms=int(dados.get("janela_ms") or CAMINHO_JANELA_S * 1000),
                    origem=str(dados.get("origem") or "entrada"),
                    motivo_recusa=dados.get("motivo_recusa"),
                    motivo=dados.get("motivo"),
                    preco_saida=float(dados["preco_saida"]) if dados.get("preco_saida") else None,
                    pontos=pontos,
                )
            except (KeyError, TypeError, ValueError):
                logger.warning("rastreador invalido em %s: %s", identificador, serializado)

        logger.info(
            "estado carregado: entradas=%.0f acertos=%.0f erros=%.0f expirados=%.0f "
            "abertas=%d caminhos=%d cooldown=%ds stop=%.0f/%.0fbps alvo=%.0f/%.0fbps timeout=%ds",
            self.estatisticas["entradas"],
            self.estatisticas["acertos"],
            self.estatisticas["erros"],
            self.estatisticas["expirados"],
            len(self.abertas),
            len(self.rastreadores),
            int(COOLDOWN_S),
            STOP_BPS_CAMBIO,
            STOP_BPS,
            GAIN_BPS_CAMBIO,
            GAIN_BPS,
            int(TIMEOUT_S),
        )

    @staticmethod
    def _decodificar(valor: Any) -> Any:
        if isinstance(valor, bytes):
            valor = valor.decode("utf-8", "replace")
        if not isinstance(valor, str):
            return valor
        try:
            return json.loads(valor)
        except json.JSONDecodeError:
            return None

    async def _salvar_abertas(self) -> None:
        try:
            # Reescreve o hash inteiro: posicao fechada nao pode ficar para tras.
            await self.redis.delete(CHAVE_ABERTAS)
            if self.abertas:
                await self.redis.hset(
                    CHAVE_ABERTAS,
                    mapping={
                        ativo: json.dumps(posicao.__dict__)
                        for ativo, posicao in self.abertas.items()
                    },
                )
        except Exception as exc:
            logger.warning("nao consegui salvar posicoes abertas: %s", exc)

    async def _salvar_rastreadores(self) -> None:
        """Persiste os caminhos em andamento, para um restart nao perde-los."""
        try:
            await self.redis.delete(CHAVE_RASTREADORES)
            if self.rastreadores:
                await self.redis.hset(
                    CHAVE_RASTREADORES,
                    mapping={
                        identificador: json.dumps(rastreador.__dict__)
                        for identificador, rastreador in self.rastreadores.items()
                    },
                )
        except Exception as exc:
            logger.warning("nao consegui salvar rastreadores: %s", exc)

    async def _salvar_estatisticas(self, pnl_bps: Optional[float] = None) -> None:
        encerradas = self.estatisticas["acertos"] + self.estatisticas["erros"] + self.estatisticas["expirados"]
        if pnl_bps is not None:
            self.estatisticas["pnl_bps_total"] += pnl_bps
        if encerradas > 0:
            self.estatisticas["pnl_bps_medio"] = self.estatisticas["pnl_bps_total"] / encerradas
        dados = {chave: str(valor) for chave, valor in self.estatisticas.items()}
        dados["atualizado_em"] = _agora().isoformat()
        try:
            await self.redis.hset(CHAVE_ESTATISTICAS, mapping=dados)
        except Exception as exc:
            logger.warning("nao consegui salvar estatisticas: %s", exc)

    # ----------------------------------------------------------------- decisoes
    async def _registrar_decisao(self, registro: Dict[str, Any]) -> None:
        registro.setdefault("ts", _agora().isoformat())
        registro.setdefault("modo", "simulado")
        try:
            serializado = json.dumps(registro)
            await self.redis.rpush(CHAVE_DECISOES, serializado)
            await self.redis.ltrim(CHAVE_DECISOES, -MAX_DECISOES, -1)
            ativo = str(registro.get("ativo") or "").strip().upper()
            if ativo:
                chave_ativo = f"{CHAVE_DECISOES_ATIVO}{ativo}"
                await self.redis.rpush(chave_ativo, serializado)
                await self.redis.ltrim(chave_ativo, -MAX_DECISOES, -1)
            await self.redis.publish(CANAL_EXECUCAO, serializado)
        except Exception as exc:
            logger.warning("nao consegui publicar decisao: %s", exc)

    @staticmethod
    def _motivo_de_recusa(payload: Dict[str, Any]) -> str:
        """Detalha por que ``pode_operar`` esta falso (para o log)."""
        if not payload.get("dentro_horario"):
            return "fora_horario_b3"
        if not payload.get("robo_ativo"):
            return "robo_ativo=false"
        if payload.get("bloqueado_por_comando"):
            return "bloqueado_por_comando"
        return "ativo_nao_autorizado"

    async def processar(self, payload: Dict[str, Any]) -> None:
        ativo = str(payload.get("ativo") or "").strip().upper()
        if not ativo:
            return
        if ATIVOS and ativo not in ATIVOS:
            return

        # Atualiza posicoes abertas com qualquer preco que chegue, mesmo sem sinal.
        await self._avaliar_posicoes(ativo, payload)
        # Grava o caminho de todos os sinais em andamento deste ativo.
        self._amostrar_rastreadores(ativo, payload)

        absorcao = payload.get("absorcao")
        if not isinstance(absorcao, dict) or not absorcao.get("lado"):
            self._em_absorcao.discard(ativo)
            return

        if ativo in self._em_absorcao:
            return  # ja decidimos nesta absorcao; espera ela sumir e voltar

        lado = str(absorcao["lado"]).upper()
        contexto = {
            "ativo": ativo,
            "lado": lado,
            "delta": float(absorcao.get("delta") or 0.0),
            "imbalance": float(absorcao.get("imbalance") or 0.0),
            "volume_agredido": float(absorcao.get("volume_agredido") or 0.0),
            "amplitude_bps": float(absorcao.get("amplitude_bps") or 0.0),
            "regime": payload.get("regime"),
        }

        if not payload.get("pode_operar"):
            self._em_absorcao.add(ativo)
            motivo = self._motivo_de_recusa(payload)
            # Fora da sessao o sinal nunca vira operacao: nao gasta arquivo.
            if motivo != "fora_horario_b3":
                self._iniciar_rastreador(
                    ativo, lado, _preco_de_entrada(payload, lado), "recusado", motivo
                )
            logger.info(
                "IGNORADO ativo=%s lado=%s motivo=%s dentro_horario=%s robo_ativo=%s autorizados=%s",
                ativo,
                lado,
                motivo,
                payload.get("dentro_horario"),
                payload.get("robo_ativo"),
                payload.get("ativos_autorizados"),
            )
            # Ignorados nao sao persistidos no historico de operacoes (ruido).
            return

        # Recusas por estado temporario NAO consomem o episodio: se o cooldown
        # expirar (ou a posicao fechar) ainda dentro da absorcao, a entrada
        # acontece. O log e limitado a uma linha a cada 10 s por ativo.
        if ativo in self.abertas:
            self._iniciar_rastreador(
                ativo, lado, _preco_de_entrada(payload, lado), "recusado", "posicao_aberta"
            )
            if self._deve_logar(ativo, f"posicao_aberta|{lado}"):
                logger.info("IGNORADO ativo=%s lado=%s motivo=posicao_aberta", ativo, lado)
            return

        decorrido = float("inf")
        if ativo in self.ultima_entrada:
            decorrido = asyncio.get_running_loop().time() - self.ultima_entrada[ativo]
        if decorrido < COOLDOWN_S:
            self._iniciar_rastreador(
                ativo, lado, _preco_de_entrada(payload, lado), "recusado", "cooldown"
            )
            if self._deve_logar(ativo, f"cooldown|{lado}"):
                logger.info(
                    "IGNORADO ativo=%s lado=%s motivo=cooldown (faltam %.0fs)",
                    ativo,
                    lado,
                    COOLDOWN_S - decorrido,
                )
            return

        self._em_absorcao.add(ativo)
        await self._abrir(ativo, lado, payload, contexto)

    def _deve_logar(self, ativo: str, chave: str) -> bool:
        """True quando a mesma recusa ainda nao foi logada no intervalo recente."""
        agora = asyncio.get_running_loop().time()
        anterior = self._ultima_recusa.get(ativo)
        if anterior and anterior[0] == chave and agora - anterior[1] < INTERVALO_LOG_IGNORADO_S:
            return False
        self._ultima_recusa[ativo] = (chave, agora)
        return True

    async def _abrir(
        self, ativo: str, lado: str, payload: Dict[str, Any], contexto: Dict[str, Any]
    ) -> None:
        last = float(payload.get("last") or 0.0)
        bid = float(payload.get("bid") or 0.0)
        ask = float(payload.get("ask") or 0.0)
        preco = (ask or last) if lado == "COMPRA" else (bid or last)
        if preco <= 0:
            logger.info("IGNORADO ativo=%s lado=%s motivo=preco_invalido", ativo, lado)
            return

        stop_bps, alvo_bps = _parametros_do_ativo(ativo)
        distancia_stop = _bps(preco, stop_bps)
        distancia_alvo = _bps(preco, alvo_bps)
        sinal = 1.0 if lado == "COMPRA" else -1.0
        # Referencia para mfe/mae e caminho: o preco que a posicao receberia
        # ao fechar agora (bid na compra, ask na venda), nao o de entrada.
        preco_referencia = _preco_de_saida(payload, lado) or preco
        posicao = PosicaoSimulada(
            ativo=ativo,
            lado=lado,
            preco_entrada=preco,
            stop=preco - sinal * distancia_stop,
            alvo=preco + sinal * distancia_alvo,
            aberto_em=_agora().isoformat(),
            aberto_monotonic=asyncio.get_running_loop().time(),
            delta=contexto["delta"],
            imbalance=contexto["imbalance"],
            regime=contexto["regime"],
            preco_ultimo=preco_referencia,
            melhor_preco=preco_referencia,
            pior_preco=preco_referencia,
        )
        self.abertas[ativo] = posicao
        self.ultima_entrada[ativo] = posicao.aberto_monotonic
        self.estatisticas["entradas"] += 1
        posicao.rastreador_id = self._iniciar_rastreador(ativo, lado, preco, "entrada")

        enviado_mt5 = False
        if ENVIAR_MT5:
            simbodo = str(payload.get("simbodo") or ativo).strip().upper()
            point = float(payload.get("point") or 0.0)
            enviado_mt5 = _enviar_ordem_mt5(
                simbodo,
                lado,
                posicao.preco_entrada,
                stop_bps,
                alvo_bps,
                point,
            )

        logger.info(
            "ENTRADA %s ativo=%s %s preco=%.2f stop=%.2f alvo=%.2f "
            "delta=%.0f imbalance=%.2f regime=%s mt5=%s",
            "REAL" if enviado_mt5 else "SIMULADA",
            ativo,
            lado,
            posicao.preco_entrada,
            posicao.stop,
            posicao.alvo,
            posicao.delta,
            posicao.imbalance,
            posicao.regime,
            enviado_mt5,
        )
        await self._registrar_decisao(
            {
                **contexto,
                "decisao": "entrada",
                "preco_entrada": round(posicao.preco_entrada, 5),
                "stop": round(posicao.stop, 5),
                "alvo": round(posicao.alvo, 5),
                "stop_bps": stop_bps,
                "alvo_bps": alvo_bps,
                "modo": "real" if ENVIAR_MT5 else "simulado",
                "enviado_mt5": enviado_mt5,
            }
        )
        await self._salvar_abertas()
        await self._salvar_rastreadores()
        await self._salvar_estatisticas()

    # --------------------------------------------------------------- caminhos
    def _iniciar_rastreador(
        self,
        ativo: str,
        lado: str,
        preco: float,
        origem: str,
        motivo_recusa: Optional[str] = None,
    ) -> Optional[str]:
        """Comeca o caminho de preco de um sinal (com posicao ou recusado)."""
        if preco <= 0:
            return None
        agora = asyncio.get_running_loop().time()
        chave = None
        if origem == "recusado":
            # A recusa se repete a cada tick: um caminho por motivo por minuto.
            chave = (ativo, motivo_recusa or "")
            anterior = self._ultimo_rastreado.get(chave)
            if anterior is not None and agora - anterior < CAMINHO_RECUSA_INTERVALO_S:
                return None
        em_uso = sum(1 for item in self.rastreadores.values() if item.ativo == ativo)
        if em_uso >= CAMINHO_MAX_RASTREADORES:
            # O caminho da posicao real tem prioridade e nunca e negado: se
            # faltar espaco, sai o recusado mais antigo do ativo. Recusado so
            # entra se houver espaco (ou se outro recusado sair).
            if not self._descartar_recusado_mais_antigo(ativo) and origem != "entrada":
                return None
        if chave is not None:
            self._ultimo_rastreado[chave] = agora
        self._sequencia_caminho += 1
        identificador = (
            f"{ativo}-{int(_agora().timestamp() * 1000)}-{self._sequencia_caminho}"
        )
        self.rastreadores[identificador] = Rastreador(
            id=identificador,
            ativo=ativo,
            lado=lado,
            preco_entrada=round(preco, 5),
            aberto_em=_agora().isoformat(),
            aberto_monotonic=agora,
            janela_ms=int(CAMINHO_JANELA_S * 1000),
            origem=origem,
            motivo_recusa=motivo_recusa,
            pontos=[[0, round(preco, 5)]],
        )
        return identificador

    def _descartar_recusado_mais_antigo(self, ativo: str) -> bool:
        """Libera espaco no limite do ativo: sai o recusado mais antigo."""
        candidatos = [
            item
            for item in self.rastreadores.values()
            if item.ativo == ativo and item.origem == "recusado"
        ]
        if not candidatos:
            return False
        antigo = min(candidatos, key=lambda item: item.aberto_monotonic)
        self.rastreadores.pop(antigo.id, None)
        logger.info(
            "caminho recusado descartado para dar lugar: ativo=%s id=%s motivo_recusa=%s pontos=%d",
            ativo,
            antigo.id,
            antigo.motivo_recusa,
            len(antigo.pontos),
        )
        return True

    def _amostrar_rastreadores(self, ativo: str, payload: Dict[str, Any]) -> None:
        """Guarda um ponto do caminho de cada sinal deste ativo."""
        agora = asyncio.get_running_loop().time()
        for rastreador in self.rastreadores.values():
            if rastreador.ativo != ativo:
                continue
            preco = _preco_de_saida(payload, rastreador.lado)
            if preco <= 0:
                continue
            self._amostrar_ponto(rastreador, preco, agora)

    @staticmethod
    def _amostrar_ponto(
        rastreador: Rastreador, preco: float, agora: float, forcar: bool = False
    ) -> None:
        """Guarda um ponto: a cada mudanca relevante ou a cada 1 s."""
        if len(rastreador.pontos) >= CAMINHO_MAX_PONTOS and not forcar:
            return
        decorrido_ms = max(0, int((agora - rastreador.aberto_monotonic) * 1000))
        if rastreador.pontos and not forcar:
            ultimo_ms, ultimo_preco = rastreador.pontos[-1]
            mudou = (
                ultimo_preco > 0
                and abs(preco - ultimo_preco) / ultimo_preco * 10000.0 >= CAMINHO_DELTA_BPS
            )
            if not mudou and decorrido_ms - int(ultimo_ms) < CAMINHO_INTERVALO_MS:
                return
        rastreador.pontos.append([decorrido_ms, round(preco, 5)])

    def _finalizar_rastreador(self, identificador: Optional[str], motivo: str, preco: float) -> None:
        """Marca a saida no caminho; o arquivo so sai no fim da janela."""
        if not identificador:
            return
        rastreador = self.rastreadores.get(identificador)
        if rastreador is None or rastreador.motivo:
            return
        rastreador.motivo = motivo
        rastreador.preco_saida = round(preco, 5)
        self._amostrar_ponto(rastreador, preco, asyncio.get_running_loop().time(), forcar=True)

    def _gravar_rastreadores_vencidos(self, agora: float) -> int:
        """Grava e descarta os caminhos cuja janela terminou."""
        gravados = 0
        for identificador, rastreador in list(self.rastreadores.items()):
            if (agora - rastreador.aberto_monotonic) * 1000.0 < rastreador.janela_ms:
                continue
            if _gravar_caminho(rastreador):
                gravados += 1
            self.rastreadores.pop(identificador, None)
        return gravados

    # ----------------------------------------------------------------- resultado
    async def _avaliar_posicoes(self, ativo: str, payload: Dict[str, Any]) -> None:
        posicao = self.abertas.get(ativo)
        if posicao is None:
            return
        # O preco que fecha a posicao: vender paga o bid, comprar paga o ask.
        preco = _preco_de_saida(payload, posicao.lado)
        if preco <= 0:
            return
        posicao.preco_ultimo = preco
        # O melhor preco depende do lado: na compra e o maior, na venda o menor.
        if posicao.lado == "COMPRA":
            posicao.melhor_preco = max(posicao.melhor_preco or preco, preco)
            posicao.pior_preco = min(posicao.pior_preco or preco, preco)
        else:
            posicao.melhor_preco = min(posicao.melhor_preco or preco, preco)
            posicao.pior_preco = max(posicao.pior_preco or preco, preco)

        # Sai no nivel da ordem (como stop/limit de verdade), nao no preco do
        # tick: o pnl fica -STOP_BPS ou +GAIN_BPS e a taxa de acerto nao infla.
        # Com o trailing o stop pode estar acima da entrada; nesse caso a saida
        # fecha no preco do tick, que e o que o ZERAR faz no MT5.
        alvo_atingido = (
            preco >= posicao.alvo if posicao.lado == "COMPRA" else preco <= posicao.alvo
        )
        stop_atingido = (
            preco <= posicao.stop if posicao.lado == "COMPRA" else preco >= posicao.stop
        )
        if alvo_atingido:
            # Alvo e ordem limitada: fecha no nivel, sem slippage.
            await self._fechar(posicao, "ACERTO", posicao.alvo, "alvo", aplicar_slippage=False)
        elif stop_atingido:
            if posicao.trailing_ativo:
                pnl = posicao.pnl_bps(_com_slippage(posicao.lado, preco))
                resultado = "ACERTO" if pnl > 0 else ("ERRO" if pnl < 0 else "EXPIRADO")
                await self._fechar(posicao, resultado, preco, "trailing")
            else:
                await self._fechar(posicao, "ERRO", posicao.stop, "stop")
        else:
            self._atualizar_trailing(posicao)

    @staticmethod
    def _atualizar_trailing(posicao: PosicaoSimulada) -> None:
        """Sobe o stop para tras do melhor preco depois de 50% do alvo."""
        if TRAILING_ATIVACAO <= 0:
            return
        distancia_alvo = abs(posicao.alvo - posicao.preco_entrada)
        if distancia_alvo <= 0 or posicao.melhor_preco is None:
            return
        sinal = 1.0 if posicao.lado == "COMPRA" else -1.0
        lucro = (posicao.melhor_preco - posicao.preco_entrada) * sinal
        if lucro < TRAILING_ATIVACAO * distancia_alvo:
            return
        novo_stop = posicao.melhor_preco - sinal * TRAILING_DISTANCIA * distancia_alvo
        if (novo_stop - posicao.stop) * sinal <= 0:
            return  # o stop so anda a favor da posicao
        posicao.stop = novo_stop
        posicao.trailing_ativo = True

    async def _fechar(
        self,
        posicao: PosicaoSimulada,
        resultado: str,
        preco: float,
        motivo: str,
        aplicar_slippage: bool = True,
    ) -> None:
        self.abertas.pop(posicao.ativo, None)
        preco_bruto = preco
        if aplicar_slippage:
            preco = _com_slippage(posicao.lado, preco)
        pnl = posicao.pnl_bps(preco)
        # O caminho continua sendo gravado ate o fim da janela; aqui so marca a
        # saida, para o arquivo dizer onde a posicao realmente fechou.
        self._finalizar_rastreador(posicao.rastreador_id, motivo, preco)
        # O trailing nao existe na ordem enviada ao MT5: fecha por ZERAR.
        if motivo == "trailing" and ENVIAR_MT5 and _enviar_zerar_mt5(posicao.ativo):
            logger.info("trailing: ZERAR enviado ao MT5 para %s", posicao.ativo)
        if resultado == "ACERTO":
            self.estatisticas["acertos"] += 1
        elif resultado == "ERRO":
            self.estatisticas["erros"] += 1
        else:
            self.estatisticas["expirados"] += 1

        await self._salvar_estatisticas(pnl)
        await self._salvar_abertas()
        await self._salvar_rastreadores()

        acertos = self.estatisticas["acertos"]
        erros = self.estatisticas["erros"]
        taxa = acertos / (acertos + erros) * 100.0 if (acertos + erros) else 0.0
        logger.info(
            "SAIDA SIMULADA ativo=%s %s resultado=%s motivo=%s entrada=%.5f saida=%.5f "
            "slip=%.2fbps pnl=%.1fbps mfe=%.1fbps mae=%.1fbps | acertos=%.0f erros=%.0f expirados=%.0f taxa=%.1f%% pnl_total=%.1fbps",
            posicao.ativo,
            posicao.lado,
            resultado,
            motivo,
            posicao.preco_entrada,
            preco,
            0.0 if not aplicar_slippage else SLIPPAGE_BPS,
            pnl,
            posicao.pnl_bps(posicao.melhor_preco or preco),
            posicao.pnl_bps(posicao.pior_preco or preco),
            acertos,
            erros,
            self.estatisticas["expirados"],
            taxa,
            self.estatisticas["pnl_bps_total"],
        )
        await self._registrar_decisao(
            {
                "ativo": posicao.ativo,
                "lado": posicao.lado,
                "decisao": "saida",
                "resultado": resultado,
                "motivo": motivo,
                "preco_entrada": round(posicao.preco_entrada, 5),
                "preco_saida_bruto": round(preco_bruto, 5),
                "preco_saida": round(preco, 5),
                "slippage_bps": 0.0 if not aplicar_slippage else SLIPPAGE_BPS,
                "pnl_bps": round(pnl, 2),
                "mfe_bps": round(posicao.pnl_bps(posicao.melhor_preco or preco), 2),
                "mae_bps": round(posicao.pnl_bps(posicao.pior_preco or preco), 2),
                "trailing": bool(posicao.trailing_ativo),
                "aberto_em": posicao.aberto_em,
                "caminho_id": posicao.rastreador_id,
                "caminho_janela_s": CAMINHO_JANELA_S,
                "taxa_acerto_pct": round(taxa, 2),
            }
        )

    async def varrer_timeouts(self) -> None:
        """Fecha por tempo as posicoes que o mercado deixou paradas."""
        loop = asyncio.get_running_loop()
        while True:
            await asyncio.sleep(INTERVALO_VARREDURA_S)
            for posicao in list(self.abertas.values()):
                if loop.time() - posicao.aberto_monotonic < TIMEOUT_S:
                    continue
                await self._fechar(posicao, "EXPIRADO", posicao.preco_ultimo, "timeout")
            if self._gravar_rastreadores_vencidos(loop.time()):
                await self._salvar_rastreadores()

    # -------------------------------------------------------------------- canal
    async def escutar(self) -> None:
        pubsub = self.redis.pubsub()
        await pubsub.subscribe(CANAL_TELEMETRIA)
        logger.info(
            "escutando %s (modo=%s, envio_mt5=%s)",
            CANAL_TELEMETRIA,
            "real" if ENVIAR_MT5 else "simulado",
            ENVIAR_MT5,
        )
        async for mensagem in pubsub.listen():
            if mensagem.get("type") != "message":
                continue
            payload = self._decodificar(mensagem.get("data"))
            if isinstance(payload, dict):
                await self.processar(payload)


async def resumo(redis: aioredis.Redis) -> None:
    """Imprime os contadores e as ultimas decisoes (para medir a taxa de acerto)."""
    bruto = await redis.hgetall(CHAVE_ESTATISTICAS)
    abertas = await redis.hgetall(CHAVE_ABERTAS)
    numeros = {chave: float(valor) for chave, valor in bruto.items() if _e_numero(valor)}
    acertos = numeros.get("acertos", 0.0)
    erros = numeros.get("erros", 0.0)
    expirados = numeros.get("expirados", 0.0)
    encerradas = acertos + erros + expirados
    taxa = acertos / (acertos + erros) * 100.0 if (acertos + erros) else 0.0

    print(f"entradas={numeros.get('entradas', 0.0):.0f} abertas={len(abertas)}")
    print(f"acertos={acertos:.0f} erros={erros:.0f} expirados={expirados:.0f} encerradas={encerradas:.0f}")
    print(f"taxa_acerto={taxa:.1f}% (acertos / (acertos + erros))")
    print(
        f"pnl_total={numeros.get('pnl_bps_total', 0.0):.1f}bps "
        f"pnl_medio={numeros.get('pnl_bps_medio', 0.0):.1f}bps"
    )

    ultimas = await redis.lrange(CHAVE_DECISOES, -10, -1)
    if ultimas:
        print("\nultimas decisoes:")
    for item in ultimas:
        dados = ExecutorSimulado._decodificar(item)
        if not isinstance(dados, dict):
            continue
        if dados.get("decisao") == "entrada":
            print(
                f"  {dados.get('ts', '')} ENTRADA {dados.get('ativo')} {dados.get('lado')} "
                f"@ {dados.get('preco_entrada')} stop={dados.get('stop')} alvo={dados.get('alvo')}"
            )
        elif dados.get("decisao") == "saida":
            print(
                f"  {dados.get('ts', '')} SAIDA {dados.get('ativo')} {dados.get('lado')} "
                f"{dados.get('resultado')} {dados.get('pnl_bps')}bps (taxa {dados.get('taxa_acerto_pct')}%)"
            )
        else:
            print(
                f"  {dados.get('ts', '')} IGNORADO {dados.get('ativo')} {dados.get('lado')} "
                f"motivo={dados.get('motivo')}"
            )


def _e_numero(valor: Any) -> bool:
    try:
        float(valor)
    except (TypeError, ValueError):
        return False
    return True


async def main() -> None:
    parser = argparse.ArgumentParser(description="Executor simulado do B3 AI Trader")
    parser.add_argument("--resumo", action="store_true", help="mostra a taxa de acerto e sai")
    argumentos = parser.parse_args()

    redis = aioredis.from_url(url_redis(), decode_responses=True)
    await redis.ping()
    logger.info("Redis conectado em %s", url_redis())

    if argumentos.resumo:
        await resumo(redis)
        await redis.aclose()
        return

    executor = ExecutorSimulado(redis)
    await executor.carregar()
    try:
        await asyncio.gather(executor.escutar(), executor.varrer_timeouts())
    finally:
        await redis.aclose()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("encerrado")
