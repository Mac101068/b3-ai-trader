#!/usr/bin/env python3
"""Camadas 3 e 5 - ciclo lento: analise macro com Gemini a cada 5 minutos.

Os ativos monitorados sao o indice US Tech 100 (USTEC, CFD na CME) e o
cambio USD/BRL. O agente consulta noticias de Brasil (Copom, fiscal, dolar)
e EUA (Fed, Payroll, Nasdaq/S&P 500) usando a ferramenta GoogleSearch e
devolve um JSON com o regime de mercado. O resultado vai para a chave Redis ``b3:estado:ia``,
que e lida pelo ciclo rapido (``ponte_macos.py``) antes de qualquer
decisao de absorcao/exaustao.

Uso:
    .venv/bin/python core_engine/cam3_gemini_agent.py

Variaveis de ambiente (lidas do .env na raiz do projeto):
    GEMINI_API_KEY   chave da API do Google AI Studio (obrigatoria)
    REDIS_URL        padrao redis://127.0.0.1:6379/0
    GEMINI_MODEL     padrao gemini-2.5-flash
    INTERVALO_IA_SEGUNDOS  padrao 300 (5 minutos)
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Literal

import redis.asyncio as aioredis
from dotenv import load_dotenv
from google import genai
from google.genai import types
from pydantic import BaseModel, Field

load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [cam3] %(message)s")
logger = logging.getLogger("cam3_gemini_agent")

CHAVE_ESTADO_IA = "b3:estado:ia"
MODELO = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
INTERVALO_S = int(os.getenv("INTERVALO_IA_SEGUNDOS", "300"))


def url_redis() -> str:
    """URL do Redis.

    O .env do compose usa o nome do servico (``redis://redis:6379/0``).
    Rodando no host, esse nome nao resolve, entao trocamos por loopback.
    """
    url = os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0")
    if url.startswith("redis://redis:"):
        url = url.replace("redis://redis:", "redis://127.0.0.1:", 1)
    return url


class AnaliseMacro(BaseModel):
    """Saida estruturada do ciclo lento."""

    regime: Literal[
        "TENDENCIA_ALTA",
        "TENDENCIA_BAIXA",
        "CONSOLIDACAO",
        "CAUTELA",
        "BLOQUEADO",
    ] = Field(description="Regime de mercado predominante para a sessao")
    multiplicador_mao: float = Field(
        ge=0.0,
        le=1.0,
        description="Fracao do tamanho padrao de posicao (0 = nao operar, 1 = tamanho cheio)",
    )
    motivo: str = Field(
        min_length=1,
        description="Resumo curto em portugues com as noticias que justificam o regime",
    )


PROMPT = """Voce e um analista macro de um robo de day trade que opera dois ativos:
- USTEC: indice US Tech 100 (Nasdaq 100), CFD negociado em dolares.
- USDBRL: cambio do dolar americano contra o real.

Pesquise na web as noticias mais recentes (ultimas 24 horas) sobre:
- EUA: Fed (FOMC/discursos), Payroll e dados de emprego, inflacao (CPI/PCE),
  resultado das big techs, Nasdaq 100 e S&P 500.
- Brasil: decisao/comunicado do Copom e Selic, risco fiscal, fluxo estrangeiro,
  dolar/BRL e intervencoes do Banco Central.

Com base nesse contexto, classifique o regime de mercado para a sessao:
- TENDENCIA_ALTA: fluxo comprador consistente e noticias favoraveis.
- TENDENCIA_BAIXA: fluxo vendedor consistente e noticias desfavoraveis.
- CONSOLIDACAO: sem direcao clara, mercado lateral.
- CAUTELA: risco elevado (evento macro, volatilidade, noticia incerta).
- BLOQUEADO: evento extremo; nao operar de jeito nenhum.

Defina ``multiplicador_mao`` entre 0.0 e 1.0 (0.0 em BLOQUEADO, valores
baixos em CAUTELA) e um ``motivo`` curto em portugues citando os fatos.
Responda apenas com o JSON no schema pedido."""


async def analisar(client: genai.Client) -> AnaliseMacro:
    """Faz uma consulta ao Gemini com busca Google e devolve a analise."""
    resposta = await client.aio.models.generate_content(
        model=MODELO,
        contents=PROMPT,
        config=types.GenerateContentConfig(
            tools=[types.Tool(google_search=types.GoogleSearch())],
            response_mime_type="application/json",
            response_schema=AnaliseMacro,
            temperature=0.2,
        ),
    )

    analise = getattr(resposta, "parsed", None)
    if isinstance(analise, AnaliseMacro):
        return analise
    if analise is not None:
        return AnaliseMacro.model_validate(analise)
    if not resposta.text:
        raise RuntimeError("Resposta vazia do Gemini")
    return AnaliseMacro.model_validate_json(resposta.text)


async def main() -> None:
    if not (os.getenv("GEMINI_API_KEY") or os.getenv("GOOGLE_API_KEY")):
        raise SystemExit("GEMINI_API_KEY nao definida (esperada no .env da raiz do projeto)")

    client = genai.Client()
    redis = aioredis.from_url(url_redis(), decode_responses=True)
    await redis.ping()
    logger.info("Redis conectado em %s; modelo=%s; intervalo=%ds", url_redis(), MODELO, INTERVALO_S)

    try:
        while True:
            try:
                analise = await analisar(client)
                await redis.set(CHAVE_ESTADO_IA, analise.model_dump_json())
                logger.info(
                    "regime=%s multiplicador_mao=%.2f motivo=%s",
                    analise.regime,
                    analise.multiplicador_mao,
                    analise.motivo,
                )
            except Exception as exc:  # mantem o ciclo vivo mesmo com falha pontual
                logger.error("falha na analise macro: %s", exc)
            await asyncio.sleep(INTERVALO_S)
    finally:
        await redis.aclose()


if __name__ == "__main__":
    try:
        asyncio.run(main())
    except KeyboardInterrupt:
        logger.info("encerrado")
