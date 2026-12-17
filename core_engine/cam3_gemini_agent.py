#!/usr/bin/env python3
"""Camadas 3 e 5 - ciclo lento: analise macro com Gemini a cada 5 minutos.

Os ativos monitorados sao USDJPY (cambio iene/dolar), US500 e USTEC
(indices S&P 500 e Nasdaq 100) e BTCUSD (Bitcoin). O agente consulta
noticias do Japao (BoJ), dos EUA (Fed, Payroll, inflacao, Nasdaq/S&P 500)
e de cripto (Bitcoin, ETFs, regulacao) usando a ferramenta GoogleSearch e
devolve um JSON com o regime de mercado. O resultado vai para a chave Redis ``b3:estado:ia``,
que e lida pelo ciclo rapido (``ponte_macos.py``) antes de qualquer
decisao de absorcao/exaustao.

Uso:
    .venv/bin/python core_engine/cam3_gemini_agent.py

Variaveis de ambiente (lidas do .env na raiz do projeto):
    IA_PROVEDOR      gemini | openai | local | auto (padrao auto)
    GEMINI_API_KEY   chave da API do Google AI Studio
    GEMINI_MODEL     padrao gemini-2.5-flash
    IA_BASE_URL      endpoint OpenAI-compativel (Groq, OpenRouter, Ollama...)
    IA_API_KEY       chave do provedor OpenAI-compativel (opcional em local)
    IA_MODELO        modelo do provedor OpenAI-compativel
    REDIS_URL        padrao redis://127.0.0.1:6379/0
    INTERVALO_IA_SEGUNDOS  padrao 300 (5 minutos)

No modo ``auto`` (padrao) tenta o Gemini; se falhar (sem chave ou cota 429)
usa o agente local gratuito, que analisa a telemetria do proprio painel.
Para usar um provedor gratuito OpenAI-compativel (ex.: Groq ou OpenRouter):
    IA_PROVEDOR=openai
    IA_BASE_URL=https://api.groq.com/openai/v1
    IA_API_KEY=<sua chave gratuita>
    IA_MODELO=llama-3.1-8b-instant
"""

from __future__ import annotations

import asyncio
import json
import logging
import os
import sys
import urllib.request
from typing import Literal, Optional

import redis.asyncio as aioredis
from dotenv import load_dotenv
from pydantic import BaseModel, Field

try:
    from google import genai
    from google.genai import types
except ImportError:  # sem o pacote google-genai o agente local continua funcionando
    genai = None
    types = None


def _resolver_env_file() -> Optional[str]:
    for i, arg in enumerate(sys.argv[1:], start=1):
        if arg == "--env-file" and i + 1 < len(sys.argv):
            return sys.argv[i + 1]
        if arg.startswith("--env-file="):
            return arg.split("=", 1)[1]
    return os.getenv("B3_ENV_FILE") or None


_ENV_FILE = _resolver_env_file()
load_dotenv(_ENV_FILE, override=bool(_ENV_FILE)) if _ENV_FILE else load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [cam3] %(message)s")
logger = logging.getLogger("cam3_gemini_agent")

CHAVE_ESTADO_IA = "b3:estado:ia"
CHAVE_ESTADO_TELEMETRIA = "b3:estado:telemetria"
MODELO = os.getenv("GEMINI_MODEL", "gemini-2.5-flash")
INTERVALO_S = int(os.getenv("INTERVALO_IA_SEGUNDOS", "300"))
PROVEDOR = os.getenv("IA_PROVEDOR", "auto").strip().lower()
IA_BASE_URL = os.getenv("IA_BASE_URL", "").rstrip("/")
IA_API_KEY = os.getenv("IA_API_KEY", "")
IA_MODELO = os.getenv("IA_MODELO", "llama-3.1-8b-instant")
CHAVES_GEMINI = ("GEMINI_API_KEY", "GOOGLE_API_KEY")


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


PROMPT = """Voce e um analista macro de um robo de day trade que opera quatro ativos:
- USDJPY: cambio do dolar americano contra o iene japones.
- US500: indice S&P 500, CFD negociado em dolares.
- USTEC: indice US Tech 100 (Nasdaq 100), CFD negociado em dolares.
- BTCUSD: Bitcoin contra o dolar americano (opera 24h).

Pesquise na web as noticias mais recentes (ultimas 24 horas) sobre:
- EUA: Fed (FOMC/discursos), Payroll e dados de emprego, inflacao (CPI/PCE),
  resultado das big techs, Nasdaq 100 e S&P 500.
- Japao: Bank of Japan (BoJ), juros, intervencao no iene e diferencial de juros
  entre EUA e Japao.
- Cripto: Bitcoin, fluxo de ETFs, regulacao e apetite por risco.

Com base nesse contexto, classifique o regime de mercado para a sessao:
- TENDENCIA_ALTA: fluxo comprador consistente e noticias favoraveis.
- TENDENCIA_BAIXA: fluxo vendedor consistente e noticias desfavoraveis.
- CONSOLIDACAO: sem direcao clara, mercado lateral.
- CAUTELA: risco elevado (evento macro, volatilidade, noticia incerta).
- BLOQUEADO: evento extremo; nao operar de jeito nenhum.

Defina ``multiplicador_mao`` entre 0.0 e 1.0 (0.0 em BLOQUEADO, valores
baixos em CAUTELA) e um ``motivo`` curto em portugues citando os fatos.
Responda apenas com o JSON no schema pedido."""


async def analisar(client) -> AnaliseMacro:
    """Faz uma consulta ao Gemini com busca Google e devolve a analise."""
    if genai is None or client is None or types is None:
        raise RuntimeError("google-genai nao instalado ou Gemini sem chave")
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


def _analisar_openai_sync() -> AnaliseMacro:
    """Chama um endpoint OpenAI-compativel (Groq, OpenRouter, Ollama...)."""
    if not IA_BASE_URL:
        raise RuntimeError("IA_BASE_URL nao definida para o provedor openai")
    corpo = {
        "model": IA_MODELO,
        "messages": [
            {
                "role": "system",
                "content": "Voce e um analista macro. Responda apenas com JSON valido no formato: regime, multiplicador_mao e motivo.",
            },
            {"role": "user", "content": PROMPT},
        ],
        "temperature": 0.2,
        "response_format": {"type": "json_object"},
    }
    cabecalhos = {"Content-Type": "application/json"}
    if IA_API_KEY:
        cabecalhos["Authorization"] = f"Bearer {IA_API_KEY}"
    requisicao = urllib.request.Request(
        f"{IA_BASE_URL}/chat/completions",
        data=json.dumps(corpo).encode("utf-8"),
        headers=cabecalhos,
        method="POST",
    )
    with urllib.request.urlopen(requisicao, timeout=60) as resposta:
        dados = json.loads(resposta.read().decode("utf-8"))
    texto = dados["choices"][0]["message"]["content"]
    if isinstance(texto, dict):
        return AnaliseMacro.model_validate(texto)
    return AnaliseMacro.model_validate_json(texto)


async def analisar_openai() -> AnaliseMacro:
    return await asyncio.to_thread(_analisar_openai_sync)


async def analisar_local(redis: aioredis.Redis) -> AnaliseMacro:
    """Agente local gratuito: deriva o regime da telemetria ja coletada."""
    try:
        bruto = await redis.hgetall(CHAVE_ESTADO_TELEMETRIA)
    except Exception:
        bruto = {}
    votos: dict[str, int] = {}
    ativos = 0
    absorcoes = 0
    for serializado in bruto.values():
        try:
            dados = json.loads(serializado) if isinstance(serializado, str) else serializado
        except (TypeError, json.JSONDecodeError):
            continue
        if not isinstance(dados, dict):
            continue
        ativos += 1
        regime = str(dados.get("regime_local") or "").upper()
        if regime:
            votos[regime] = votos.get(regime, 0) + 1
        if dados.get("absorcao"):
            absorcoes += 1
    alta = votos.get("TENDENCIA_ALTA", 0)
    baixa = votos.get("TENDENCIA_BAIXA", 0)
    if alta > baixa and alta >= max(1, ativos // 2):
        regime = "TENDENCIA_ALTA"
        multiplicador = 0.8
    elif baixa > alta and baixa >= max(1, ativos // 2):
        regime = "TENDENCIA_BAIXA"
        multiplicador = 0.8
    elif absorcoes > 0:
        regime = "CONSOLIDACAO"
        multiplicador = 0.7
    else:
        regime = "CAUTELA" if ativos == 0 else "CONSOLIDACAO"
        multiplicador = 0.4 if ativos == 0 else 0.6
    motivo = (
        f"Agente local gratuito: {ativos} ativo(s) na telemetria, "
        f"alta={alta}, baixa={baixa}, absorcoes={absorcoes}. "
        "Sem busca web; use IA_PROVEDOR=openai para Groq/OpenRouter/Ollama."
    )
    return AnaliseMacro(regime=regime, multiplicador_mao=multiplicador, motivo=motivo)


async def main() -> None:
    tem_chave_gemini = any(os.getenv(chave) for chave in CHAVES_GEMINI)
    client = None
    if genai is not None and tem_chave_gemini:
        try:
            client = genai.Client()
        except Exception as exc:
            logger.warning("Gemini indisponivel: %s", exc)

    if PROVEDOR == "gemini" and client is None:
        logger.warning("Gemini sem chave; usando agente local gratuito")
    if PROVEDOR == "openai" and not IA_BASE_URL:
        logger.warning("IA_BASE_URL vazia; usando agente local gratuito")

    redis = aioredis.from_url(url_redis(), decode_responses=True)
    await redis.ping()
    _u = url_redis()
    _u_seg = f"{_u.split('://', 1)[0]}://***@{_u.split('@', 1)[1]}" if "://" in _u and "@" in _u else _u
    logger.info(
        "Redis conectado em %s; provedor=%s modelo=%s intervalo=%ds",
        _u_seg,
        PROVEDOR,
        MODELO if PROVEDOR == "gemini" else IA_MODELO,
        INTERVALO_S,
    )

    try:
        while True:
            try:
                analise: Optional[AnaliseMacro] = None
                if PROVEDOR == "local":
                    analise = await analisar_local(redis)
                elif PROVEDOR == "openai" and IA_BASE_URL:
                    try:
                        analise = await analisar_openai()
                    except Exception as exc:
                        logger.warning("falha no provedor openai (%s); usando agente local", exc)
                        analise = await analisar_local(redis)
                elif PROVEDOR == "gemini" or (PROVEDOR == "auto" and client is not None):
                    if client is None:
                        analise = await analisar_local(redis)
                    else:
                        try:
                            analise = await analisar(client)
                        except Exception as exc:
                            logger.warning("falha no Gemini (%s); usando agente local gratuito", exc)
                            analise = await analisar_local(redis)
                else:
                    analise = await analisar_local(redis)

                await redis.set(CHAVE_ESTADO_IA, analise.model_dump_json())
                logger.info(
                    "provedor=%s regime=%s multiplicador_mao=%.2f motivo=%s",
                    PROVEDOR,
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
