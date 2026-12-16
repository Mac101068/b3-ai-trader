#!/usr/bin/env python3
"""Injetor de cripto: alimenta a telemetria com trades publicos da Binance.

Esta conta do MT5 (MetaQuotes-Demo) nao tem simbolo cripto - os nomes parecidos
(BIT, BITC, BITX, BTCU, BTCS) sao acoes da Nasdaq. Para medir o sinal 24h, este
processo faz o papel do EA no ativo BTCUSD: le os negocios publicos da Binance
e grava ``ponte_tele_BTCUSD.json`` em ``MQL5\\Files``, no MESMO formato que o
``PonteMacB3`` grava. A ponte ja observa essa pasta, canoniza o nome para
BTCUSD, trata como mercado 24h e o detector sem book cuida da falta de DOM -
executor e painel nao mudam.

Cada negocio publico da Binance tem o lado agressor marcado (``m`` = comprador
era passivo), o que permite montar delta e imbalance de agressao igual ao EA:

    flags = FLAG_TICK | FLAG_AGRESSAO_COMPRA  (taker comprou)
    flags = FLAG_TICK | FLAG_AGRESSAO_VENDA   (taker vendeu)

Nao ha book: ``book_bid``/``book_ask`` vao zerados.

O ritmo importa: o detector de absorcao trabalha em "30 ticks", entao os trades
sao gravados um a um a cada ``INJETOR_ESCRITA_S`` (padrao 40 ms, ~25 ticks/s).
Se a fila acumular (mercado mais rapido que a ponte) ele acelera e grava sem
espera. Despejar o lote de uma vez faria a ponte ler um snapshot por lote e a
janela de 30 ticks passaria a cobrir dezenas de segundos, diluindo os picos.

Uso:
    .venv/bin/python core_engine/injetor_cripto.py

Variaveis de ambiente:
    INJETOR_SIMBOLO      padrao BTCUSD (nome do ativo na telemetria)
    INJETOR_PAR          padrao BTCUSDT (par negociado na Binance)
    INJETOR_ESCRITA_S    padrao 0.04 (ritmo de gravacao de cada trade)
    INJETOR_CONSULTA_S   padrao 0.5 (cadencia de consulta a Binance)
    INJETOR_FONTE        padrao https://api.binance.com
    PONTE_DIR_MT5        pasta do EA (mesmo padrao da ponte)
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import time
from typing import Optional

import httpx

try:
    from caminhos_mt5 import dir_mt5_files
except ImportError:  # executado como modulo (python -m core_engine.injetor_cripto)
    from core_engine.caminhos_mt5 import dir_mt5_files

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [injetor] %(message)s")
logger = logging.getLogger("injetor_cripto")
# O httpx loga cada requisicao em INFO; aqui so interessam falhas.
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

SIMBOLO = os.getenv("INJETOR_SIMBOLO", "BTCUSD").strip().upper()
PAR = os.getenv("INJETOR_PAR", "BTCUSDT").strip().upper()
ESCRITA_S = float(os.getenv("INJETOR_ESCRITA_S", "0.04"))
CONSULTA_S = float(os.getenv("INJETOR_CONSULTA_S", "0.5"))
FONTE = os.getenv("INJETOR_FONTE", "https://api.binance.com").rstrip("/")

# Windows nativo: %APPDATA%\MetaQuotes\Terminal\<ID>\MQL5\Files
# macOS (Wine): caminho antigo. PONTE_DIR_MT5 tem prioridade.
DIR_MT5_ARQUIVOS = str(dir_mt5_files())
ARQUIVO = f"ponte_tele_{SIMBOLO}.json"

# Mesmos bits do PonteMacB3.mq5 / ponte_macos.py.
FLAG_TICK = 1
FLAG_AGRESSAO_COMPRA = 32
FLAG_AGRESSAO_VENDA = 64

TRADES_INICIAIS = 120          # no boot, so o historico recente
TRADES_POR_CONSULTA = 1000     # a Binance devolve no maximo 1000 por chamada
INTERVALO_LOG_S = 10.0
FILA_MAX = 5000

# Preenchidos pelo coletor e lidos pelo escritor (mesmo event loop).
melhor_bid = 0.0
melhor_ask = 0.0


def escrever_snapshot(preco: float, volume: float, flags: int, bid: float, ask: float) -> None:
    """Grava o snapshot com tmp + replace (a ponte nunca le JSON pela metade)."""
    dados = {
        "ativo": SIMBOLO,
        "last": round(preco, 2),
        "vol": volume,
        "flags": flags,
        "bid": round(bid, 2),
        "ask": round(ask, 2),
        "book_bid": 0.0,
        "book_ask": 0.0,
        "point": float(os.getenv("INJETOR_POINT", "0.01")),
    }
    caminho = os.path.join(DIR_MT5_ARQUIVOS, ARQUIVO)
    temporario = caminho + ".tmp"
    os.makedirs(DIR_MT5_ARQUIVOS, exist_ok=True)
    with open(temporario, "w", encoding="utf-8") as arquivo:
        json.dump(dados, arquivo, separators=(",", ":"))
    os.replace(temporario, caminho)


async def ler_json(cliente: httpx.AsyncClient, caminho: str, params: dict) -> object:
    resposta = await cliente.get(f"{FONTE}{caminho}", params=params)
    resposta.raise_for_status()
    return resposta.json()


async def coletar(cliente: httpx.AsyncClient, fila: "asyncio.Queue[tuple]") -> None:
    """Consulta a Binance e enfileira cada trade como um snapshot."""
    global melhor_bid, melhor_ask
    ultimo_id: Optional[int] = None
    volta = 0
    falhas = 0

    while True:
        try:
            volta += 1
            # bid/ask mudam pouco: atualiza a cada ~2 s e economiza peso da API.
            if volta % 4 == 1:
                book = await ler_json(cliente, "/api/v3/ticker/bookTicker", {"symbol": PAR})
                melhor_bid = float(book.get("bidPrice") or 0.0)
                melhor_ask = float(book.get("askPrice") or 0.0)

            params = {"symbol": PAR, "limit": TRADES_POR_CONSULTA}
            if ultimo_id is not None:
                params["fromId"] = ultimo_id + 1
            trades = await ler_json(cliente, "/api/v3/aggTrades", params)
            if ultimo_id is None:
                trades = trades[-TRADES_INICIAIS:]

            for trade in trades:
                preco = float(trade["p"])
                volume = float(trade["q"])
                # m=True => comprador era passivo => o vendedor agrediu.
                flags = FLAG_TICK | (
                    FLAG_AGRESSAO_VENDA if trade.get("m") else FLAG_AGRESSAO_COMPRA
                )
                ultimo_id = int(trade["a"])
                # Fila cheia = ponte mais lenta que o mercado: descarta o mais antigo.
                if fila.full():
                    try:
                        fila.get_nowait()
                    except asyncio.QueueEmpty:
                        pass
                await fila.put((preco, volume, flags))

            falhas = 0
            await asyncio.sleep(CONSULTA_S)
        except (httpx.HTTPError, KeyError, TypeError, ValueError, OSError) as exc:
            falhas += 1
            logger.warning("falha na consulta (%d): %s", falhas, exc)
            await asyncio.sleep(min(30.0, 2.0 * falhas))


async def escrever(fila: "asyncio.Queue[tuple]") -> None:
    """Grava os snapshots em ritmo constante, para o tick nao vir em rajada."""
    escritos = 0
    ultimo_log = time.monotonic()
    while True:
        preco, volume, flags = await fila.get()
        escrever_snapshot(preco, volume, flags, melhor_bid, melhor_ask)
        escritos += 1
        agora = time.monotonic()
        if agora - ultimo_log >= INTERVALO_LOG_S:
            ultimo_log = agora
            logger.info(
                "par=%s bid=%.2f ask=%.2f snapshots=%d fila=%d",
                PAR,
                melhor_bid,
                melhor_ask,
                escritos,
                fila.qsize(),
            )
        await asyncio.sleep(ESCRITA_S if fila.qsize() < 20 else 0.0)


async def principal() -> None:
    os.makedirs(DIR_MT5_ARQUIVOS, exist_ok=True)
    logger.info(
        "injetando %s (%s) em %s a cada %.0f ms",
        SIMBOLO,
        PAR,
        os.path.join(DIR_MT5_ARQUIVOS, ARQUIVO),
        ESCRITA_S * 1000,
    )
    fila: "asyncio.Queue[tuple]" = asyncio.Queue(maxsize=FILA_MAX)
    async with httpx.AsyncClient(timeout=10.0) as cliente:
        await asyncio.gather(coletar(cliente, fila), escrever(fila))


if __name__ == "__main__":
    try:
        asyncio.run(principal())
    except KeyboardInterrupt:
        logger.info("encerrado")
