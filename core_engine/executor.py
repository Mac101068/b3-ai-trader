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
import functools
import json
import logging
import os
import sys
import threading
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Dict, List, Optional
from zoneinfo import ZoneInfo

import redis.asyncio as aioredis
from dotenv import load_dotenv

try:

    from ativos_comum import CONTRATO_UNIDADES, POINTS_POR_ATIVO
    from auto_calibrador import (
        CHAVE_AUTOCAL_CONFIG,
        CHAVE_AUTOCAL_ESTADO,
        CHAVE_AUTOCAL_HIST,
        MAX_HISTORICO_REDIS,
        AutoCalibrador,
    )
    from caminhos_mt5 import dir_mt5_files
    from giro_renko import GiroRenko
    from seguranca_usd import calcular_seguranca_usd, normalizar_parametros
    from tendencia_macro import calcular_tendencia_perna_maior, tendencia_permite_lado
    from tendencia_nova import (
        MAGIC_TENDENCIA_NOVA,
        analisar_estrutura_tendencia,
        atualizar_trailing_estrutural,
        calcular_stop_estrutural,
        confirmar_reversao_por_exaustao,
        identificador_perna,
    )

except ImportError:  # executado como modulo (python -m core_engine.executor)

    from core_engine.ativos_comum import CONTRATO_UNIDADES, POINTS_POR_ATIVO
    from core_engine.auto_calibrador import (
        CHAVE_AUTOCAL_CONFIG,
        CHAVE_AUTOCAL_ESTADO,
        CHAVE_AUTOCAL_HIST,
        MAX_HISTORICO_REDIS,
        AutoCalibrador,
    )
    from core_engine.caminhos_mt5 import dir_mt5_files
    from core_engine.giro_renko import GiroRenko
    from core_engine.seguranca_usd import calcular_seguranca_usd, normalizar_parametros
    from core_engine.tendencia_macro import calcular_tendencia_perna_maior, tendencia_permite_lado
    from core_engine.tendencia_nova import (
        MAGIC_TENDENCIA_NOVA,
        analisar_estrutura_tendencia,
        atualizar_trailing_estrutural,
        calcular_stop_estrutural,
        confirmar_reversao_por_exaustao,
        identificador_perna,
    )

def _resolver_env_file() -> Optional[str]:
    for i, arg in enumerate(sys.argv[1:], start=1):
        if arg == "--env-file" and i + 1 < len(sys.argv):
            return sys.argv[i + 1]
        if arg.startswith("--env-file="):
            return arg.split("=", 1)[1]
    return os.getenv("B3_ENV_FILE") or None

_ENV_FILE = _resolver_env_file()
load_dotenv(_ENV_FILE, override=bool(_ENV_FILE)) if _ENV_FILE else load_dotenv()

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s [executor] %(message)s")

logger = logging.getLogger("executor_simulado")

_MT5_LOCK = threading.RLock()


def _com_lock_mt5(fn):
    """Serializa chamadas IPC ao MetaTrader5 entre threads para evitar mt5.shutdown() concorrente."""
    @functools.wraps(fn)
    def _wrapper(*args, **kwargs):
        with _MT5_LOCK:
            return fn(*args, **kwargs)
    return _wrapper

CANAL_TELEMETRIA = os.getenv("REDIS_CANAL_TELEMETRIA", "b3:canal:telemetria")

CANAL_EXECUCAO = os.getenv("REDIS_CANAL_EXECUCAO", "b3:canal:execucao")

CHAVE_ESTATISTICAS = "b3:executor:simulado"

CHAVE_DECISOES = "b3:executor:decisoes"

# Historico por ativo: a lista global guarda so as 500 ultimas e um ativo 24h

# (BTCUSD) empurra os demais para fora. Aqui cada ativo tem as suas 500.

CHAVE_DECISOES_ATIVO = "b3:executor:decisoes:ativo:"

CHAVE_ABERTAS = "b3:executor:abertas"

CHAVE_RASTREADORES = "b3:executor:rastreadores"

CHAVE_CONFIG_RISCO = "b3:config:risco"

CHAVE_CONTROLE_ATIVOS = "b3:controle:ativos"

# Bloqueio global do panico: existe = bloqueado; so sai com DESBLOQUEAR.
CHAVE_BLOQUEIO_PANICO = "b3:controle:bloqueio"

# Espera entre zerar tudo e conferir no MT5 o que sobrou.
PANICO_ESPERA_S = 2.0

CHAVE_CONFIG_RENKO = "b3:config:renko"

CHAVE_CONFIG_SEGURANCA = "b3:config:seguranca"
CHAVE_CONFIG_GIRO_LAB = "b3:config:giro_lab"

# Posicoes reais lidas do MT5 (MetaTrader5 no host) para o painel.

CHAVE_MT5_POSICOES = "b3:mt5:posicoes"

# Estado do scalper Renko (posicao de giro, independente da entrada).

CHAVE_GIRO = "b3:executor:giro"

# Tickets com SL/TP ajustado manualmente pelo operador (persiste entre restarts).

CHAVE_SLTP_MANUAL = "b3:executor:sltp_manual"
CHAVE_PARCIAIS_MANUAIS = "b3:executor:parciais_manuais"

INTERVALO_MT5_S = 2.0

CANAL_COMANDOS = os.getenv("REDIS_CANAL_COMANDOS", "b3:canal:comandos")

# Unidades do contrato por lote, para converter bps em USD aproximado.

MAX_DECISOES = 500

INTERVALO_VARREDURA_S = 1.0

# Recusa por cooldown/posicao aberta pode se repetir a cada tick: loga no maximo 1x.

INTERVALO_LOG_IGNORADO_S = 10.0

COOLDOWN_S = float(os.getenv("EXECUTOR_COOLDOWN_S", "120"))

MACD_STOP_ZERO = os.getenv("EXECUTOR_MACD_STOP_ZERO", "1").strip().lower() not in {"0", "false", "nao", "off"}

# Entrada por absorcao/telemetria (1) ou somente MACD_ZERO e Giro (0).
ABSORCAO_ATIVA = os.getenv("EXECUTOR_ABSORCAO_ATIVA", "1").strip().lower() not in {"0", "false", "nao", "off"}

# Bloqueio de entrada contra o histograma MACD: compra so com hist > 0, venda so com hist < 0.
MACD_BLOQUEAR_CONTRARIO = os.getenv("PONTE_MACD_BLOQUEAR_CONTRARIO", "1").strip().lower() not in {"0", "false", "nao", "off", ""}

# Entrada propria do MACD pela linha zero (histograma direcao_macd).
# Lista separada por virgula; vazia desliga. BTCUSD por padrao.
MACD_ZERO_ATIVOS = {
    a.strip().upper()
    for a in os.getenv("EXECUTOR_MACD_ZERO_ATIVOS", "BTCUSD").split(",")
    if a.strip()
}

# Estrategia TENDENCIA_NOVA (acompanhamento de perna macro do inicio a reversao, em paralelo).
TENDENCIA_NOVA_ATIVA = os.getenv("EXECUTOR_TENDENCIA_NOVA_ATIVA", "1").strip().lower() not in {
    "0", "false", "nao", "off",
}
TENDENCIA_NOVA_ATIVOS = {
    a.strip().upper()
    for a in os.getenv("EXECUTOR_TENDENCIA_NOVA_ATIVOS", "").split(",")
    if a.strip()
}
TENDENCIA_NOVA_LOTE = max(0.0, float(os.getenv("EXECUTOR_TENDENCIA_NOVA_LOTE", "0.0")))
TENDENCIA_NOVA_PARCIAL_FRACAO = max(
    0.0, min(0.9, float(os.getenv("EXECUTOR_TENDENCIA_NOVA_PARCIAL_FRACAO", "0.50")))
)
TENDENCIA_NOVA_PARCIAL_BRICKS = max(
    0.5, float(os.getenv("EXECUTOR_TENDENCIA_NOVA_PARCIAL_BRICKS", "3.0"))
)
TENDENCIA_NOVA_MARGEM_STOP_BRICKS = max(
    0.2, float(os.getenv("EXECUTOR_TENDENCIA_NOVA_MARGEM_STOP_BRICKS", "1.0"))
)
TENDENCIA_NOVA_COOLDOWN_S = max(
    0.0, float(os.getenv("EXECUTOR_TENDENCIA_NOVA_COOLDOWN_S", "60.0"))
)
TENDENCIA_NOVA_EXAUSTAO = os.getenv("EXECUTOR_TENDENCIA_NOVA_EXAUSTAO", "1").strip().lower() not in {
    "0", "false", "nao", "off",
}
TENDENCIA_NOVA_EXAUSTAO_BRICKS = max(
    0.5, float(os.getenv("EXECUTOR_TENDENCIA_NOVA_EXAUSTAO_BRICKS", "2.0"))
)
CHAVE_TENDENCIA_NOVA_ABERTAS = "b3:executor:tendencia_nova"

# Buffer do stop de seguranca do MACD em ticks (2 por padrao).
MACD_STOP_TICKS = max(0.0, float(os.getenv("EXECUTOR_MACD_STOP_TICKS", "2")))

# Contrato (lote MT5) fixo da ordem mae do MACD, independente do Giro.

MACD_ZERO_LOTE = max(0.0, float(os.getenv("EXECUTOR_MACD_ZERO_LOTE", "0.5")))

# Tempo maximo de espera pela confirmacao de execucao do MT5 (s).

MT5_CONFIRMACAO_S = max(0.0, float(os.getenv("EXECUTOR_MT5_CONFIRMACAO_S", "3.0")))


# Tempo de bloqueio de reentrada no mesmo lado apos fechamento manual (X).
MACD_BLOQUEIO_MANUAL_S = max(0.0, float(os.getenv("EXECUTOR_MACD_BLOQUEIO_MANUAL_S", "300")))

# Filtro minimo de forca do histograma MACD (bps) para entrada.
MACD_HIST_MIN_BPS = max(0.0, float(os.getenv("EXECUTOR_MACD_HIST_MIN_BPS", "0.5")))

# Teto opcional do histograma MACD (bps): evita entradas em extensao forte demais.
MACD_HIST_MAX_BPS = max(0.0, float(os.getenv("EXECUTOR_MACD_HIST_MAX_BPS", "0.0")))

# Saida da linha zero somente com histograma da barra M1 fechada (evita whipsaw de tick).
MACD_SAIDA_BARRA_FECHADA = os.getenv("EXECUTOR_MACD_SAIDA_BARRA_FECHADA", "1").strip().lower() not in {
    "0", "false", "nao", "off"
}

# Filtro de tendencia macro por Pernas Maiores (ZigZag em multiplos de brick)
FILTRO_PERNA_MAIOR = os.getenv("EXECUTOR_FILTRO_PERNA_MAIOR", "1").strip().lower() not in {
    "0", "false", "nao", "off"
}
PERNA_MAIOR_BRICKS = max(2.0, float(os.getenv("EXECUTOR_PERNA_MAIOR_BRICKS", "4.0")))

# Saidas parciais automaticas (2/1/1 -> 50% na P1, 25% na P2, 25% no trailing).
PARCIAIS_ATIVO = os.getenv("EXECUTOR_PARCIAIS_ATIVO", "1").strip().lower() not in {
    "0", "false", "nao", "off"
}
PARCIAIS_MANUAIS_ATIVO = os.getenv("EXECUTOR_PARCIAIS_MANUAIS_ATIVO", "0").strip().lower() not in {
    "0", "false", "nao", "off"
}
PARCIAL_P1_FRACAO = max(0.0, min(0.9, float(os.getenv("EXECUTOR_PARCIAL_P1_FRACAO", "0.50"))))
PARCIAL_P2_FRACAO = max(0.0, min(0.9, float(os.getenv("EXECUTOR_PARCIAL_P2_FRACAO", "0.25"))))

STOP_BPS = float(os.getenv("EXECUTOR_STOP_BPS", "20"))

GAIN_BPS = float(os.getenv("EXECUTOR_GAIN_BPS", "30"))

# Cambio anda pouco: 20/30 bps quase nunca sao tocados e toda posicao expirava

# pelo tempo. Nestes ativos o stop e o alvo sao menores e proporcionais ao

# movimento tipico do par, para a taxa de acerto ficar mensuravel.

ATIVOS_CAMBIO = {

    ativo.strip().upper()

    for ativo in os.getenv(

        "EXECUTOR_ATIVOS_CAMBIO",

        "USDJPY,AUDJPY,CADJPY,NZDJPY,SGDJPY,USDBRL,EURUSD,GBPUSD",

    ).split(",")

    if ativo.strip()

}

STOP_BPS_CAMBIO = float(os.getenv("EXECUTOR_STOP_BPS_CAMBIO", "4"))

GAIN_BPS_CAMBIO = float(os.getenv("EXECUTOR_GAIN_BPS_CAMBIO", "6"))

# Trailing stop: quando o lucro chega a 50% do alvo, o stop sobe para 50% do

# alvo atras do melhor preco. Assim uma operacao que ja estava no lucro nao

# fecha no negativo. Zero desliga.

TRAILING_ATIVACAO = float(os.getenv("EXECUTOR_TRAILING_ATIVACAO", "0.70"))

TRAILING_DISTANCIA = float(os.getenv("EXECUTOR_TRAILING_DISTANCIA", "0.40"))

# Break Even por pontos na B3 (WIN: +100 pts -> trava +50 pts; WDO: +4 pts -> trava +2 pts)
BE_GATILHO_WIN = float(os.getenv("EXECUTOR_BE_GATILHO_WIN", "100"))

BE_PROTECAO_WIN = float(os.getenv("EXECUTOR_BE_PROTECAO_WIN", "50"))

BE_GATILHO_WDO = float(os.getenv("EXECUTOR_BE_GATILHO_WDO", "4"))

BE_PROTECAO_WDO = float(os.getenv("EXECUTOR_BE_PROTECAO_WDO", "2"))

# Trailing Stop por pontos na B3 (WIN: a partir de +120 pts segue a 40 pts; WDO: +5.0 pts segue a 2.0 pts)
TS_GATILHO_WIN = float(os.getenv("EXECUTOR_TS_GATILHO_WIN", "120"))

TS_DISTANCIA_WIN = float(os.getenv("EXECUTOR_TS_DISTANCIA_WIN", "40"))

TS_GATILHO_WDO = float(os.getenv("EXECUTOR_TS_GATILHO_WDO", "5"))

TS_DISTANCIA_WDO = float(os.getenv("EXECUTOR_TS_DISTANCIA_WDO", "2"))

# Break Even e Trailing Stop em bps para Forex/Ouro (mesmo padrao de protecao da B3)
BE_GATILHO_BPS_FX = float(os.getenv("EXECUTOR_BE_GATILHO_BPS_FX", "10.0"))

BE_PROTECAO_BPS_FX = float(os.getenv("EXECUTOR_BE_PROTECAO_BPS_FX", "3.0"))

TS_GATILHO_BPS_FX = float(os.getenv("EXECUTOR_TS_GATILHO_BPS_FX", "12.0"))

TS_DISTANCIA_BPS_FX = float(os.getenv("EXECUTOR_TS_DISTANCIA_BPS_FX", "5.0"))

BE_GATILHO_BPS_XAU = float(os.getenv("EXECUTOR_BE_GATILHO_BPS_XAU", "15.0"))

BE_PROTECAO_BPS_XAU = float(os.getenv("EXECUTOR_BE_PROTECAO_BPS_XAU", "5.0"))

TS_GATILHO_BPS_XAU = float(os.getenv("EXECUTOR_TS_GATILHO_BPS_XAU", "20.0"))

TS_DISTANCIA_BPS_XAU = float(os.getenv("EXECUTOR_TS_DISTANCIA_BPS_XAU", "8.0"))

TS_PASSO_MIN_BPS_FX = float(os.getenv("EXECUTOR_TS_PASSO_MIN_BPS_FX", "1.0"))

MAX_SPREAD_FRACAO_STOP = float(os.getenv("EXECUTOR_MAX_SPREAD_FRACAO_STOP", "0.25"))

COOLDOWN_POS_STOP_MULT = float(os.getenv("EXECUTOR_COOLDOWN_POS_STOP_MULT", "2.0"))

COOLDOWN_LADO_OPOSTO_S = float(os.getenv("EXECUTOR_COOLDOWN_LADO_OPOSTO_S", "0"))

BLOQUEIO_MESMO_LADO_STOP_S = float(os.getenv("EXECUTOR_BLOQUEIO_MESMO_LADO_STOP_S", "900"))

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

TZ_BRT = ZoneInfo("America/Sao_Paulo")

_PERFIL_B3 = (
    str(_ENV_FILE or "").lower().endswith(".env.b3")
    or str(DIR_CAMINHOS).lower().endswith("caminhos_b3")
)

_ARQ_HIST_PADRAO = "historico_pnl_diario_b3.json" if _PERFIL_B3 else "historico_pnl_diario.json"

ARQUIVO_HISTORICO_DIARIO = os.getenv(
    "EXECUTOR_ARQUIVO_HISTORICO_DIARIO",
    os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "dados", _ARQ_HIST_PADRAO),
)

_RAIZ_PROJETO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ARQUIVO_TENDENCIA_NOVA_OPS = os.getenv(
    "EXECUTOR_ARQUIVO_TENDENCIA_NOVA_OPS",
    os.path.join(_RAIZ_PROJETO, "dados", "tendencia_nova_operacoes_b3.jsonl" if _PERFIL_B3 else "tendencia_nova_operacoes.jsonl"),
)
ARQUIVO_TENDENCIA_NOVA_RESUMO = os.getenv(
    "EXECUTOR_ARQUIVO_TENDENCIA_NOVA_RESUMO",
    os.path.join(_RAIZ_PROJETO, "dados", "tendencia_nova_resumo_b3.json" if _PERFIL_B3 else "tendencia_nova_resumo.json"),
)

def _data_hoje_brt() -> str:
    return datetime.now(TZ_BRT).strftime("%Y-%m-%d")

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

# Ativos cuja direcao da absorcao deve ser invertida na execucao (ex.: USDJPY,USDCHF,USDCAD,XAUUSD,WDOF27).
# Validado no Kaggle v2: enquanto GBPUSD/AUDUSD/AUDCAD/WING27 lucram no lado direto da ponte,
# os ativos abaixo apresentam retorno consistente no lado reverso.
ATIVOS_INVERTER_SINAL = {
    a.strip().upper()
    for a in os.getenv("EXECUTOR_INVERTER_ATIVOS", "").split(",")
    if a.strip()
}

# Envio real para o MT5 (arquivo de comando do EA).

ENVIAR_MT5 = os.getenv("EXECUTOR_ENVIAR_MT5", "0").lower() not in {"0", "false", "nao", "no"}

LOTE_MT5 = float(os.getenv("EXECUTOR_LOTE_MT5", "1.0"))

# Lote por ativo: ajusta o tamanho do lote para igualar exposição financeira

# entre ativos de tamanhos de contrato diferentes (ex: XAUUSD 100oz vs USTEC 1 unit).

# Valores padrão: 1.0 = lote padrão, 0.1 = 1/10 lote, etc.

# Deixe em 1.0 para ativos onde o lote padrão já é apropriado.

# Lotes padrao por ativo para equalizar exposicao financeira entre contratos
# de tamanhos diferentes. XAUUSD: 1 lot = 100 oz (~360k) -> 0.01 lot (~1 oz).
# Forex: 1 lot = 100k unidades -> 0.1 lot. Indices e BTC: 1 lot padrao.
LOTES_PADRAO_POR_ATIVO = {
    "USTEC": 0.28,
    "US500": 1.0,
    "HK50": 1.0,
    "BTCUSD": 0.04,
    "USDJPY": 0.92,
    "AUDJPY": 0.56,
    "CADJPY": 0.56,
    "NZDJPY": 0.56,
    "SGDJPY": 0.56,
    "EURUSD": 0.76,
    "GBPUSD": 0.76,
    "XAUUSD": 0.04,
    "USDBRL": 1.0,
    "AUDUSD": 0.56,
    "USDCHF": 0.56,
    "AUDCAD": 0.40,
    "USDCAD": 0.60,
}

LOTE_POR_ATIVO = {
    ativo: float(os.getenv(f"EXECUTOR_LOTE_{ativo.upper()}", str(LOTES_PADRAO_POR_ATIVO.get(ativo, 1.0))))
    for ativo in [
        "USTEC", "US500", "HK50", "BTCUSD", "USDJPY", "AUDJPY", "CADJPY",
        "NZDJPY", "SGDJPY", "EURUSD", "GBPUSD", "XAUUSD", "USDBRL",
        "AUDUSD", "USDCHF", "AUDCAD", "USDCAD",
    ]
}

# Windows nativo: %APPDATA%\MetaQuotes\Terminal\<ID>\MQL5\Files

# macOS (Wine): caminho antigo. PONTE_DIR_MT5 tem prioridade.

DIR_MT5_ARQUIVOS = str(dir_mt5_files())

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

def _resolver_lado_execucao(ativo: str, lado_sinal: str) -> tuple[str, bool]:

    """Aplica inversao de lado para ativos configurados em EXECUTOR_INVERTER_ATIVOS."""

    lado_orig = str(lado_sinal or "").strip().upper()

    if (ativo or "").strip().upper() in ATIVOS_INVERTER_SINAL and lado_orig in {"COMPRA", "VENDA"}:

        return ("VENDA" if lado_orig == "COMPRA" else "COMPRA"), True

    return lado_orig, False

def _parametros_do_ativo(ativo: str) -> tuple[float, float]:

    """Devolve (stop_bps, alvo_bps) padrao conforme env individual ou classe."""

    sym = (ativo or "").strip().upper()

    stop_base, alvo_base = (STOP_BPS_CAMBIO, GAIN_BPS_CAMBIO) if sym in ATIVOS_CAMBIO else (STOP_BPS, GAIN_BPS)

    try:

        st_env = os.getenv(f"EXECUTOR_STOP_BPS_{sym}", "").strip()

        if st_env:

            val_st = float(st_env)

            if val_st > 0:

                stop_base = val_st

    except (TypeError, ValueError):

        pass

    try:

        al_env = os.getenv(f"EXECUTOR_GAIN_BPS_{sym}", "").strip()

        if al_env:

            val_al = float(al_env)

            if val_al > 0:

                alvo_base = val_al

    except (TypeError, ValueError):

        pass

    return stop_base, alvo_base

def _pct_para_bps(valor: Any) -> Optional[float]:

    """Converte percentual (0,20 = 20 bps) em bps; None se ausente ou invalido."""

    try:

        pct = float(valor)

    except (TypeError, ValueError):

        return None

    if pct <= 0:

        return None

    return pct * 100.0

def _enviar_zerar_mt5(simbodo: str) -> bool:

    """Fecha no MT5 somente a ordem mae do simbolo, sem apagar comandos do Giro."""

    simbolo_norm = (simbodo or "").strip().upper()

    if simbolo_norm in ATIVOS_SEM_MT5:

        return False

    nome = _nome_arquivo_ativo(simbodo)

    caminho = os.path.join(DIR_MT5_ARQUIVOS, f"ponte_cmd_{nome}.txt")

    temporario = caminho + ".tmp"

    try:

        os.makedirs(DIR_MT5_ARQUIVOS, exist_ok=True)

        existentes = ""
        if os.path.isfile(caminho):
            try:
                with open(caminho, "r", encoding="utf-8") as arq_ant:
                    existentes = arq_ant.read().strip()
            except OSError:
                existentes = ""
        # Prioriza o ZERAR da ordem mae antes de comandos pendentes do Giro, sem duplicar ZERAR ja pendente.
        linhas_exist = [ln.strip() for ln in existentes.splitlines() if ln.strip() and ln.strip().upper() != "ZERAR"]
        conteudo = "ZERAR\n" + ("\n".join(linhas_exist) + "\n" if linhas_exist else "")

        with open(temporario, "w", encoding="utf-8") as arquivo:

            arquivo.write(conteudo)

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


def _cancelar_comando_pendente_mt5(simbodo: str, comando: str) -> bool:
    """Remove do arquivo a ordem enviada que ainda nao foi lida pelo EA."""
    comando_norm = (comando or "").strip()
    if not comando_norm:
        return False
    caminho = os.path.join(DIR_MT5_ARQUIVOS, f"ponte_cmd_{_nome_arquivo_ativo(simbodo)}.txt")
    temporario = caminho + ".tmp"
    try:
        if not os.path.isfile(caminho):
            return False
        with open(caminho, "r", encoding="utf-8") as arquivo:
            linhas = arquivo.read().splitlines()
        restantes = []
        removido = False
        for linha in linhas:
            if not removido and linha.strip() == comando_norm:
                removido = True
                continue
            restantes.append(linha)
        if not removido:
            return False
        restantes = [linha for linha in restantes if linha.strip()]
        conteudo = ("\n".join(restantes) + "\n") if restantes else ""
        with open(temporario, "w", encoding="utf-8") as arquivo:
            arquivo.write(conteudo)
        os.replace(temporario, caminho)
        return True
    except OSError as exc:
        logger.warning("nao consegui cancelar comando pendente em %s: %s", caminho, exc)
        return False


def _tick_size_b3(ativo: str) -> float:

    """Tamanho minimo de variacao de preco na B3 (WIN=5.0 pts, WDO=0.5 pt)."""

    sym = (ativo or "").strip().upper()

    if sym.startswith(("WIN", "IND")):

        return 5.0

    if sym.startswith(("WDO", "DOL")):

        return 0.5

    return 0.0

def _arredondar_tick_b3(ativo: str, preco: float) -> float:

    tick = _tick_size_b3(ativo)

    if tick <= 0 or preco <= 0:

        return preco

    return round(round(preco / tick) * tick, 4)

def _parametros_be_b3(ativo: str) -> tuple[float, float]:

    """Devolve (gatilho_pts, protecao_pts) de Break Even para ativos B3; (0, 0) nos demais."""

    sym = (ativo or "").strip().upper()

    if sym.startswith(("WIN", "IND")):

        return max(0.0, BE_GATILHO_WIN), max(0.0, BE_PROTECAO_WIN)

    if sym.startswith(("WDO", "DOL")):

        return max(0.0, BE_GATILHO_WDO), max(0.0, BE_PROTECAO_WDO)

    return 0.0, 0.0

def _parametros_ts_b3(ativo: str) -> tuple[float, float]:

    """Devolve (gatilho_pts, distancia_pts) de Trailing Stop por pontos na B3; (0, 0) nos demais."""

    sym = (ativo or "").strip().upper()

    if sym.startswith(("WIN", "IND")):

        return max(0.0, TS_GATILHO_WIN), max(0.0, TS_DISTANCIA_WIN)

    if sym.startswith(("WDO", "DOL")):

        return max(0.0, TS_GATILHO_WDO), max(0.0, TS_DISTANCIA_WDO)

    return 0.0, 0.0

def _parametros_be_fx(ativo: str) -> tuple[float, float]:

    """Devolve (gatilho_bps, protecao_bps) de Break Even para Forex/Ouro; (0, 0) na B3."""

    sym = (ativo or "").strip().upper()

    if _tick_size_b3(sym) > 0:

        return 0.0, 0.0

    if sym in {"XAUUSD", "BTCUSD", "USTEC", "US500"}:

        return max(0.0, BE_GATILHO_BPS_XAU), max(0.0, BE_PROTECAO_BPS_XAU)

    return max(0.0, BE_GATILHO_BPS_FX), max(0.0, BE_PROTECAO_BPS_FX)

def _parametros_ts_fx(ativo: str) -> tuple[float, float]:

    """Devolve (gatilho_bps, distancia_bps) de Trailing Stop para Forex/Ouro; (0, 0) na B3."""

    sym = (ativo or "").strip().upper()

    if _tick_size_b3(sym) > 0:

        return 0.0, 0.0

    if sym in {"XAUUSD", "BTCUSD", "USTEC", "US500"}:

        return max(0.0, TS_GATILHO_BPS_XAU), max(0.0, TS_DISTANCIA_BPS_XAU)

    return max(0.0, TS_GATILHO_BPS_FX), max(0.0, TS_DISTANCIA_BPS_FX)

def _enviar_ordem_mt5(

    simbodo: str,

    lado: str,

    preco: float,

    stop_bps: float,

    gain_bps: float,

    point: float,

    lote: Optional[float] = None,

) -> Optional[str]:

    """Escreve ponte_cmd_<ativo>.txt no formato COMPRA|lotes|stop|gain.

    A linha e anexada as comandos pendentes para nunca sobrescrever o Giro.
    Devolve o comando gravado (str) ou None se a ordem nao foi enviada.
    """

    simbolo_norm = (simbodo or "").strip().upper()

    if simbolo_norm in ATIVOS_SEM_MT5:

        logger.warning(

            "ordem para %s bloqueada: ativo nao existe no MT5; "

            "nenhum ponte_cmd_%s.txt foi escrito",

            simbolo_norm,

            _nome_arquivo_ativo(simbodo),

        )

        return None

    if point <= 0:

        point = POINTS_POR_ATIVO.get((simbodo or "").strip().upper(), 0.0)

    if point <= 0:

        logger.warning("sem point para %s; ordem nao enviada ao MT5", simbodo)

        return None

    stop_points = max(1, int(round(stop_bps * preco / 10000.0 / point)))

    gain_points = max(0, int(round(gain_bps * preco / 10000.0 / point)))

    # Na B3 (WIN=5.0, WDO=0.5), SL/TP precisam ser multiplos exatos do tick_size para a XP aceitar.
    tick_b3 = _tick_size_b3(simbolo_norm)

    if tick_b3 > 0 and point > 0:

        passo_pts = max(1, int(round(tick_b3 / point)))

        stop_points = max(passo_pts, int(round(stop_points / passo_pts)) * passo_pts)

        if gain_points > 0:
            gain_points = max(passo_pts, int(round(gain_points / passo_pts)) * passo_pts)

    acao = "COMPRA" if lado == "COMPRA" else "VENDA"

    lote = lote if lote is not None else LOTE_POR_ATIVO.get((simbodo or "").strip().upper(), LOTE_MT5)

    comando = f"{acao}|{lote:g}|{stop_points}|{gain_points}"

    nome = _nome_arquivo_ativo(simbodo)

    caminho = os.path.join(DIR_MT5_ARQUIVOS, f"ponte_cmd_{nome}.txt")

    temporario = caminho + ".tmp"

    try:

        os.makedirs(DIR_MT5_ARQUIVOS, exist_ok=True)

        existentes = ""
        if os.path.isfile(caminho):
            try:
                with open(caminho, "r", encoding="utf-8") as arq_ant:
                    existentes = arq_ant.read().strip()
            except OSError:
                existentes = ""
        # Prioriza a ordem mae antes de comandos pendentes do Giro.
        conteudo = comando + "\n" + (existentes + "\n" if existentes else "")

        with open(temporario, "w", encoding="utf-8") as arquivo:

            arquivo.write(conteudo)

        os.replace(temporario, caminho)

    except OSError as exc:

        logger.error("falha ao gravar ordem em %s: %s", caminho, exc)

        return None

    logger.info(

        "-> MT5 %s %s: %s (stop=%d pts gain=%d pts point=%.8f)",

        simbodo,

        acao,

        comando,

        stop_points,

        gain_points,

        point,

    )

    return comando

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

    breakeven_ativo: bool = False

    # Caminho de preco que acompanha esta posicao (ver Rastreador).

    rastreador_id: Optional[str] = None

    # Estrategia que abriu a posicao: ABSORCAO ou MACD_ZERO.
    origem: str = "ABSORCAO"

        # Contrato usado na ordem (ordem mae MACD usa lote proprio).

    lote: Optional[float] = None

    # Motivo da protecao ativa (breakeven/trailing) para registrar a saida.
    motivo_protecao: Optional[str] = None

    # Ticket real da posicao no MT5 (preenchido na confirmacao ou reconciliacao).
    ticket: Optional[int] = None

    # Controle de saidas parciais automaticas (2 / 1 / 1).
    lote_inicial: float = 0.0
    parcial_p1_feita: bool = False
    parcial_p2_feita: bool = False
    parcial_p1_preco: float = 0.0
    parcial_p2_preco: float = 0.0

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

    lado_executado: Optional[str] = None

    sinal_invertido: bool = False

    features: Optional[Dict[str, Any]] = None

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

        "lado_executado": rastreador.lado_executado or rastreador.lado,

        "sinal_invertido": bool(rastreador.sinal_invertido),

        "preco_entrada": rastreador.preco_entrada,

        "aberto_em": rastreador.aberto_em,

        "fechado_em": _agora().isoformat(),

        "motivo": motivo,

        "origem": rastreador.origem,

        "motivo_recusa": rastreador.motivo_recusa,

        "preco_saida": round(rastreador.preco_saida, 5) if rastreador.preco_saida else None,

        "janela_ms": rastreador.janela_ms,

        "slippage_bps": SLIPPAGE_BPS,

        "features": rastreador.features,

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
        self.abertas_tendencia: Dict[str, PosicaoSimulada] = {}
        self._tendencia_ultima_dir: Dict[str, str] = {}
        self._tendencia_ultima_perna: Dict[str, str] = {}
        self._tendencia_cooldown_ate: Dict[str, float] = {}
        self._exaustao_recente: Dict[str, Tuple[float, Dict[str, Any]]] = {}

        # Caminhos de preco em andamento (com posicao ou de sinal recusado).

        self.rastreadores: Dict[str, Rastreador] = {}

        # Dois sinais podem chegar no mesmo milissegundo: o contador evita que

        # um caminho substitua o outro no dicionario.

        self._sequencia_caminho = 0

        self._ultimo_rastreado: Dict[tuple, float] = {}

        self.ultima_entrada: Dict[str, float] = {}

        # Cooldown explicito apos fechamento (dobrado em stop) e bloqueio do mesmo lado apos stop.

        self._cooldown_ate: Dict[str, float] = {}

        self._ultimo_stop_lado: Dict[str, tuple[str, float]] = {}

        # Borda de subida: so decide quando a absorcao aparece, nao a cada tick.

        self._em_absorcao: "set[str]" = set()

        # Fechamento M1 do histograma MACD para a entrada pela linha zero.
        self._macd_zero_minuto: Dict[str, int] = {}
        self._macd_zero_hist: Dict[str, float] = {}
        self._bloqueio_manual_lado: Dict[str, tuple[str, float]] = {}
        self._macd_hist_fechado: Dict[str, float] = {}

        # Ultima recusa logada por ativo: (chave, instante), evita spam no log.

        self._ultima_recusa: Dict[str, Any] = {}

        # Controle do operador: "PLAY" (padrao) ou "PAUSE" por ativo.

        self.pausados: "set[str]" = set()

        # Panico acionado: nenhuma entrada nova ate o operador liberar.
        self.bloqueado: bool = False

        # Scalper Renko (giro) e dados da conta vistos na ultima telemetria.

        self.giro = GiroRenko()

        self._conta_login: Any = None

        self._conta_modo: Any = None

        # Configuracao de risco (inclui stop_financeiro_usd), recarregada a cada 1 s.

        self._config: Dict[str, Any] = {}

        self._config_ts = 0.0

        self._seguranca_cache: Dict[str, Any] = {}

        self._seguranca_ts = 0.0

        self.estatisticas: Dict[str, float] = {

            "entradas": 0.0,

            "acertos": 0.0,

            "erros": 0.0,

            "expirados": 0.0,

            "pnl_bps_total": 0.0,

            "pnl_bps_medio": 0.0,

        }

        self.data_pregao: str = _data_hoje_brt()

        self._ultimo_hist_dia_ts: float = 0.0

        # Tickets cujo SL/TP foi ajustado manualmente pelo operador no grafico (protege contra sobrescrita do TP PM)
        self._tickets_sltp_manual: "set[int]" = set()
        # Controle de parciais automaticas (2/1/1) para ordens manuais (chave: ticket)
        self._parciais_manuais: Dict[int, Dict[str, Any]] = {}
        self._parciais_manuais_locks: Dict[int, asyncio.Lock] = {}

        # Trava anti re-adocao: impede ping-pong (_fechar -> reconciliar -> _fechar) enquanto o MT5 processa o ZERAR
        self._tickets_fechados_pendentes: Dict[int, float] = {}
        self._fechamento_recente: Dict[str, float] = {}

        # Auto-Calibrador por regime de frequencia (inicia sempre em SUGERIR = shadow mode seguro)
        eh_b3_exec = "b3xp" in str(CANAL_COMANDOS).lower() or os.getenv("EXECUTOR_MOEDA", "USD").upper() == "BRL"
        log_autocal = Path(__file__).resolve().parent.parent / "dados" / (
            "autocalibrador_log_b3.jsonl" if eh_b3_exec else "autocalibrador_log.jsonl"
        )
        self.auto_calibrador = AutoCalibrador(
            modo_padrao=os.getenv("EXECUTOR_AUTOCAL_MODO", "SUGERIR"),
            pausar_extremo=os.getenv("EXECUTOR_AUTOCAL_PAUSAR_EXTREMO", "0") == "1",
            arquivo_log=log_autocal,
        )
        self._autocal_seg_override: Dict[str, Dict[str, float]] = {}
        self._autocal_brick_base: Dict[str, float] = {}
        self._autocal_ativos_aplicados: "set[str]" = set()
        self._autocal_pausados_extremo: "set[str]" = set()

        # Confirmacao da execucao MT5: uma ordem por vez, espera o resultado da ponte.
        self._ordem_lock = asyncio.Lock()
        self._ordem_futuro: Optional[asyncio.Future] = None
        self._ordem_esperada: Optional[tuple[str, float]] = None
        # Momento da ultima ordem enviada ao MT5 (evita reconciliar durante a confirmacao).
        self._ultima_tentativa_ordem: float = 0.0

    # ------------------------------------------------------------------ estado

    async def _carregar_estatisticas(self) -> None:
        """Recupera contadores e a data do pregao da execucao anterior."""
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
        if bruto.get("data_pregao"):
            self.data_pregao = str(bruto["data_pregao"]).strip()
        else:
            self.data_pregao = _data_hoje_brt()

    async def _carregar_posicoes(self) -> None:
        """Reconstroi as posicoes simuladas abertas gravadas no Redis."""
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
                    breakeven_ativo=bool(dados.get("breakeven_ativo")),
                    rastreador_id=dados.get("rastreador_id"),
                    origem=str(dados.get("origem") or "ABSORCAO"),
                    lote=float(dados["lote"]) if dados.get("lote") else None,
                    motivo_protecao=dados.get("motivo_protecao"),
                    ticket=int(dados["ticket"]) if dados.get("ticket") else None,
                    lote_inicial=float(dados.get("lote_inicial") or dados.get("lote") or 0.0),
                    parcial_p1_feita=bool(dados.get("parcial_p1_feita")),
                    parcial_p2_feita=bool(dados.get("parcial_p2_feita")),
                    parcial_p1_preco=float(dados.get("parcial_p1_preco") or 0.0),
                    parcial_p2_preco=float(dados.get("parcial_p2_preco") or 0.0),
                )
            except (KeyError, TypeError, ValueError):
                logger.warning("posicao simulada invalida em %s: %s", ativo, serializado)

        await self._carregar_tendencia_nova()

    async def _carregar_tendencia_nova(self) -> None:
        """Reconstroi as posicoes abertas da estrategia TENDENCIA_NOVA gravadas no Redis."""
        try:
            abertas = await self.redis.hgetall(CHAVE_TENDENCIA_NOVA_ABERTAS)
        except Exception as exc:
            logger.warning("nao consegui ler %s: %s", CHAVE_TENDENCIA_NOVA_ABERTAS, exc)
            abertas = {}
        for ativo, serializado in abertas.items():
            dados = self._decodificar(serializado)
            if not isinstance(dados, dict):
                continue
            try:
                self.abertas_tendencia[ativo] = PosicaoSimulada(
                    ativo=dados["ativo"],
                    lado=dados["lado"],
                    preco_entrada=float(dados["preco_entrada"]),
                    stop=float(dados["stop"]),
                    alvo=float(dados.get("alvo") or 0.0),
                    aberto_em=str(dados["aberto_em"]),
                    aberto_monotonic=float(dados["aberto_monotonic"]),
                    delta=float(dados.get("delta") or 0.0),
                    imbalance=float(dados.get("imbalance") or 0.0),
                    regime=dados.get("regime"),
                    preco_ultimo=float(dados.get("preco_ultimo") or 0.0),
                    melhor_preco=float(dados["melhor_preco"]) if dados.get("melhor_preco") else None,
                    pior_preco=float(dados["pior_preco"]) if dados.get("pior_preco") else None,
                    trailing_ativo=bool(dados.get("trailing_ativo")),
                    breakeven_ativo=bool(dados.get("breakeven_ativo")),
                    rastreador_id=dados.get("rastreador_id"),
                    origem=str(dados.get("origem") or "TENDENCIA_NOVA"),
                    lote=float(dados["lote"]) if dados.get("lote") else None,
                    motivo_protecao=dados.get("motivo_protecao"),
                    ticket=int(dados["ticket"]) if dados.get("ticket") else None,
                    lote_inicial=float(dados.get("lote_inicial") or dados.get("lote") or 0.0),
                    parcial_p1_feita=bool(dados.get("parcial_p1_feita")),
                    parcial_p2_feita=bool(dados.get("parcial_p2_feita")),
                    parcial_p1_preco=float(dados.get("parcial_p1_preco") or 0.0),
                    parcial_p2_preco=float(dados.get("parcial_p2_preco") or 0.0),
                )
            except (KeyError, TypeError, ValueError):
                logger.warning("posicao TENDENCIA_NOVA invalida em %s: %s", ativo, serializado)

    async def _carregar_rastreadores(self) -> None:
        """Reconstroi os caminhos de preco em andamento."""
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

    async def _carregar_controles(self) -> None:
        """Restaura os ativos pausados pelo operador."""
        try:
            controles = await self.redis.hgetall(CHAVE_CONTROLE_ATIVOS)
            for ativo, estado in controles.items():
                if str(estado).strip().upper() == "PAUSE":
                    self.pausados.add(str(ativo).strip().upper())
        except Exception as exc:
            logger.warning("nao consegui ler controles de ativo: %s", exc)
        try:
            self.bloqueado = bool(await self.redis.get(CHAVE_BLOQUEIO_PANICO))
        except Exception as exc:
            # Sem saber o estado do panico, o seguro e nao abrir nada.
            self.bloqueado = True
            logger.error("nao consegui ler o bloqueio de panico; entradas bloqueadas: %s", exc)
        if self.bloqueado:
            logger.warning("executor iniciou BLOQUEADO pelo panico; use DESBLOQUEAR para liberar")

    async def _carregar_giro(self) -> None:
        """Restaura o estado do Giro, os blocos Renko e a faixa de topo/fundo."""
        try:
            bruto_giro = await self.redis.get(CHAVE_GIRO)
            dados_giro = self._decodificar(bruto_giro) if bruto_giro else None
            if isinstance(dados_giro, dict):
                self.giro.carregar(dados_giro)
        except Exception as exc:
            logger.warning("nao consegui ler estado do giro: %s", exc)
        try:
            blocos_renko = await self.redis.hgetall(CHAVE_CONFIG_RENKO)
            for ativo_r, val_r in blocos_renko.items():
                try:
                    fv = float(val_r)
                    if fv > 0:
                        self.giro.definir_bloco(str(ativo_r), fv)
                except (TypeError, ValueError):
                    pass
        except Exception as exc:
            logger.warning("nao consegui ler blocos Renko (%s): %s", CHAVE_CONFIG_RENKO, exc)
        # Semeia a faixa estrutural de topo/fundo (20m) do Giro a partir das velas M1 no Redis
        try:
            chaves_velas = await self.redis.keys("b3:historico:velas1m:*")
            for chave_v in chaves_velas:
                sym_v = str(chave_v).split(":")[-1].strip().upper()
                if not sym_v:
                    continue
                bruto_v = await self.redis.get(chave_v)
                velas_v = self._decodificar(bruto_v) if bruto_v else None
                if isinstance(velas_v, list) and velas_v:
                    n_sem = self.giro.semear_faixa(sym_v, velas_v)
                    if n_sem:
                        logger.info("faixa topo/fundo semeada para %s (%d velas M1)", sym_v, n_sem)
        except Exception as exc:
            logger.warning("nao consegui semear faixa topo/fundo: %s", exc)

    async def _carregar_tickets_sltp_manual(self) -> None:
        """Recupera do Redis os tickets protegidos contra sobrescrita do TP PM."""
        try:
            bruto = await self.redis.get(CHAVE_SLTP_MANUAL)
        except Exception as exc:
            logger.warning("nao consegui ler %s: %s", CHAVE_SLTP_MANUAL, exc)
            return
        dados = self._decodificar(bruto) if bruto else None
        if isinstance(dados, list):
            self._tickets_sltp_manual = {int(t) for t in dados if str(t).isdigit() and int(t) > 0}

    async def _salvar_tickets_sltp_manual(self) -> None:
        """Persiste no Redis os tickets com SL/TP manual protegido."""
        try:
            await self.redis.set(
                CHAVE_SLTP_MANUAL,
                json.dumps(sorted(self._tickets_sltp_manual)),
            )
        except Exception as exc:
            logger.warning("nao consegui salvar %s: %s", CHAVE_SLTP_MANUAL, exc)

    async def carregar(self) -> None:
        """Recupera contadores e posicoes abertas de uma execucao anterior."""
        await self._carregar_estatisticas()
        await self._carregar_posicoes()
        await self._carregar_tendencia_nova()
        await self._carregar_rastreadores()
        await self._carregar_controles()
        await self._carregar_giro()
        await self._carregar_tickets_sltp_manual()
        if not PARCIAIS_MANUAIS_ATIVO:
            self._parciais_manuais.clear()
            await self._salvar_parciais_manuais()
        if not self.giro.data_pregao:
            self.giro.data_pregao = self.data_pregao
        await self._verificar_virada_dia()
        logger.info(
            "estado carregado: entradas=%.0f acertos=%.0f erros=%.0f expirados=%.0f "
            "abertas=%d caminhos=%d cooldown=%ds stop=%.0f/%.0fbps alvo=%.0f/%.0fbps timeout=%ds",
            self.estatisticas["entradas"], self.estatisticas["acertos"],
            self.estatisticas["erros"], self.estatisticas["expirados"],
            len(self.abertas), len(self.rastreadores), int(COOLDOWN_S),
            STOP_BPS_CAMBIO, STOP_BPS, GAIN_BPS_CAMBIO, GAIN_BPS, int(TIMEOUT_S),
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

    async def _verificar_fechamento_b3_diario(self, dados_mt5: Dict[str, Any]) -> None:
        """As 18:00 BRT (configuravel via EXECUTOR_B3_ZERAR_HORA), encerra todas as ordens B3 (auto, manual e pendentes)."""
        cfg = os.getenv("EXECUTOR_B3_ZERAR_HORA", "").strip().lower()
        if cfg in ("0", "off", "false", "nao", "no"):
            return
        eh_perfil_b3 = str(os.getenv("EXECUTOR_DIR_CAMINHOS", "")).lower().endswith("caminhos_b3") or str(
            dados_mt5.get("moeda") or ""
        ).strip().upper() == "BRL"
        if not cfg and not eh_perfil_b3:
            return
        hora_str = cfg if (":" in cfg) else "18:00"
        try:
            hh, mm = [int(x) for x in hora_str.split(":", 1)]
        except Exception:
            hh, mm = 18, 0

        dt = datetime.now(TZ_BRT)
        if (dt.hour, dt.minute) < (hh, mm):
            return

        hoje = dt.strftime("%Y-%m-%d")
        agora_mono = asyncio.get_running_loop().time()
        if getattr(self, "_b3_zerado_dia", None) == hoje and (agora_mono - getattr(self, "_b3_zerado_ts", 0.0)) < 30.0:
            return

        posicoes = dados_mt5.get("posicoes") or []
        alvos = {self._ativo_da_posicao(p) for p in posicoes}
        alvos |= set(self.abertas)
        alvos |= set(self.abertas_tendencia)
        for sym, est in self.giro.ativos.items():
            if est.get("giro") or (est.get("hedge") or {}).get("abertas"):
                alvos.add(sym)
        alvos.discard("")
        # Em conta mista sem cfg explicita, filtra apenas ativos B3; com perfil B3/cfg explicita, zera tudo.
        if not cfg:
            alvos = {s for s in alvos if s.startswith(("WIN", "WDO", "IND", "DOL"))}

        if not alvos and not (eh_perfil_b3 and getattr(self, "_b3_zerado_dia", None) != hoje):
            return

        self._b3_zerado_dia = hoje
        self._b3_zerado_ts = agora_mono

        erros: List[str] = []
        for sym in sorted(alvos):
            try:
                await self._zerar_ativo(sym)
            except Exception as exc:
                erros.append(f"{sym}: {exc}")
            if ENVIAR_MT5:
                try:
                    res_m = await asyncio.to_thread(self._zerar_manual_ativo_mt5_sync, sym)
                    if res_m.get("erro"):
                        erros.append(f"{sym} manual: {res_m['erro']}")
                except Exception as exc:
                    erros.append(f"{sym} manual: {exc}")
        if ENVIAR_MT5:
            try:
                res_p = await asyncio.to_thread(self._cancelar_todas_pendentes_mt5_sync)
                if res_p.get("erro"):
                    erros.append(f"pendentes: {res_p['erro']}")
            except Exception as exc:
                erros.append(f"pendentes: {exc}")

        if alvos or erros:
            logger.warning(
                "FECHAMENTO B3 (%02d:%02d BRT): encerradas ordens auto/manuais/pendentes alvos=%s erros=%s",
                hh, mm, sorted(alvos), erros,
            )

    async def _verificar_virada_dia(self) -> bool:

        """Na virada do dia (00:00 BRT), zera contadores diarios preservando posicoes abertas."""

        hoje = _data_hoje_brt()

        mudou_exec = bool(self.data_pregao and self.data_pregao != hoje)

        mudou_giro = self.giro.resetar_dia(hoje)

        if not mudou_exec and not mudou_giro:

            self.data_pregao = hoje

            return False

        anterior = self.data_pregao

        if mudou_exec:

            for k in list(self.estatisticas):

                self.estatisticas[k] = 0.0

            self.data_pregao = hoje

            await self._salvar_estatisticas()

        if mudou_giro:

            await self._salvar_giro()

        logger.info(
            "VIRADA DE DIA (%s -> %s): contadores diarios zerados (posicoes abertas preservadas)",
            anterior, hoje,
        )

        return True

    @staticmethod

    def _salvar_historico_diario_sync(dados_mt5: Dict[str, Any]) -> None:

        """Persiste o resumo diario real do MT5 em dados/historico_pnl_diario*.json."""

        dia = dados_mt5.get("dia")

        if not isinstance(dia, dict) or not dia.get("data_brt"):

            return

        data_brt = str(dia["data_brt"])

        try:

            os.makedirs(os.path.dirname(os.path.abspath(ARQUIVO_HISTORICO_DIARIO)), exist_ok=True)

            historico: Dict[str, Any] = {}

            if os.path.isfile(ARQUIVO_HISTORICO_DIARIO):

                try:

                    with open(ARQUIVO_HISTORICO_DIARIO, "r", encoding="utf-8") as arq:

                        lido = json.load(arq)

                        if isinstance(lido, dict):

                            historico = lido

                except (OSError, json.JSONDecodeError):

                    historico = {}

            historico[data_brt] = {
                "data_brt": data_brt,
                "conta": dados_mt5.get("conta"),
                "moeda": dados_mt5.get("moeda"),
                "saldo": dados_mt5.get("saldo"),
                "equity": dados_mt5.get("equity"),
                "realizado": dia.get("realizado", 0.0),
                "comissao": dia.get("comissao", 0.0),
                "flutuante": dia.get("flutuante", 0.0),
                "liquido": dia.get("liquido", 0.0),
                "fechados": dia.get("fechados", 0),
                "wins": dia.get("wins", 0),
                "losses": dia.get("losses", 0),
                "por_ativo": dia.get("por_ativo", {}),
                "por_origem": dia.get("por_origem", {}),
                "atualizado_em": dados_mt5.get("atualizado_em"),
            }

            tmp = ARQUIVO_HISTORICO_DIARIO + ".tmp"

            with open(tmp, "w", encoding="utf-8") as arq:

                json.dump(historico, arq, ensure_ascii=False, indent=2, sort_keys=True)

            os.replace(tmp, ARQUIVO_HISTORICO_DIARIO)

        except OSError as exc:

            logger.warning("falha ao salvar historico diario %s: %s", ARQUIVO_HISTORICO_DIARIO, exc)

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

    async def _salvar_tendencia_nova(self) -> None:
        try:
            await self.redis.delete(CHAVE_TENDENCIA_NOVA_ABERTAS)
            if self.abertas_tendencia:
                await self.redis.hset(
                    CHAVE_TENDENCIA_NOVA_ABERTAS,
                    mapping={
                        ativo: json.dumps(posicao.__dict__)
                        for ativo, posicao in self.abertas_tendencia.items()
                    },
                )
        except Exception as exc:
            logger.warning("nao consegui salvar posicoes TENDENCIA_NOVA: %s", exc)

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

        dados["data_pregao"] = self.data_pregao

        dados["atualizado_em"] = _agora().isoformat()

        try:

            await self.redis.hset(CHAVE_ESTATISTICAS, mapping=dados)

        except Exception as exc:

            logger.warning("nao consegui salvar estatisticas: %s", exc)

    async def _ler_config(self) -> Dict[str, Any]:

        """Config de risco em cache (1 s) para ler parametros e stop financeiro."""

        agora = asyncio.get_running_loop().time()

        if agora - self._config_ts < 1.0 and self._config:

            return self._config

        self._config_ts = agora

        try:

            bruto = await self.redis.get(CHAVE_CONFIG_RISCO)

        except Exception:

            return self._config

        if not bruto:

            return self._config

        try:

            dados = json.loads(bruto)

        except json.JSONDecodeError:

            return self._config

        if isinstance(dados, dict):

            self._config = dados

        return self._config

    async def _lote_para_ativo(self, ativo: str) -> float:

        """Resolve o tamanho do lote MT5 para o ativo.

        Prioridade: parametros_ativos[ativo].lote > LOTE_POR_ATIVO (env/padrao).

        """

        ativo = (ativo or "").strip().upper()

        padrao = LOTE_POR_ATIVO.get(ativo, LOTE_MT5)

        config = await self._ler_config()

        if not isinstance(config, dict):

            return padrao

        por_ativo = config.get("parametros_ativos")

        if isinstance(por_ativo, dict):

            item = por_ativo.get(ativo)

            if item is None:

                item = next(

                    (v for k, v in por_ativo.items() if str(k).strip().upper() == ativo),

                    None,

                )

            if isinstance(item, dict):

                try:

                    lote = float(item.get("lote"))

                    if lote > 0:

                        return lote

                except (TypeError, ValueError):

                    pass

        return padrao

    async def _resolver_parametros(self, ativo: str) -> tuple[float, float, float]:

        """Resolve (stop_bps, alvo_bps, cooldown_s) pela configuracao de risco.

        Prioridade: parametros_ativos[ativo] > percentuais globais

        (stop_loss_pct/take_profit_pct) > padroes de ambiente por classe.

        """

        ativo = (ativo or "").strip().upper()

        stop_bps, alvo_bps = _parametros_do_ativo(ativo)

        cooldown_s = COOLDOWN_S

        config = await self._ler_config()

        if not isinstance(config, dict):

            return stop_bps, alvo_bps, cooldown_s

        pct_stop = _pct_para_bps(config.get("stop_loss_pct"))

        pct_alvo = _pct_para_bps(config.get("take_profit_pct"))

        if pct_stop is not None:

            stop_bps = pct_stop

        if pct_alvo is not None:

            alvo_bps = pct_alvo

        por_ativo = config.get("parametros_ativos")

        if isinstance(por_ativo, dict):

            item = por_ativo.get(ativo)

            if item is None:

                item = next(

                    (v for k, v in por_ativo.items() if str(k).strip().upper() == ativo),

                    None,

                )

            if isinstance(item, dict):

                pct_stop = _pct_para_bps(item.get("stop_loss_pct"))

                pct_alvo = _pct_para_bps(item.get("take_profit_pct"))

                if pct_stop is not None:

                    stop_bps = pct_stop

                if pct_alvo is not None:

                    alvo_bps = pct_alvo

                try:

                    cd = float(item.get("cooldown_s"))

                    if cd >= 0:

                        cooldown_s = cd

                except (TypeError, ValueError):

                    pass

        return stop_bps, alvo_bps, cooldown_s

    @staticmethod

    def _pnl_usd(posicao: PosicaoSimulada, preco: float, lote: Optional[float] = None) -> float:

        """Resultado financeiro aproximado na moeda do mercado (BRL na B3, USD no Forex/Ouro)."""

        ativo = (posicao.ativo or "").strip().upper()

        if lote is None:

            lote = LOTE_POR_ATIVO.get(ativo, LOTE_MT5)

        if ativo.startswith(("WIN", "IND")):

            sinal = 1.0 if posicao.lado == "COMPRA" else -1.0

            # B3 WIN: R$ 0,20 por ponto por contrato
            fator_conversao = 0.20
            return (preco - posicao.preco_entrada) * sinal * fator_conversao * lote

        if ativo.startswith(("WDO", "DOL")):

            sinal = 1.0 if posicao.lado == "COMPRA" else -1.0

            # B3 WDO: R$ 10,00 por ponto por contrato (tick 0.5 = R$ 5,00)
            fator_conversao = 10.0
            return (preco - posicao.preco_entrada) * sinal * fator_conversao * lote

        unidades = CONTRATO_UNIDADES.get(ativo, 1.0)

        if ativo.endswith("JPY") or ativo.startswith("USD") or ativo in {"AUDCAD"}:

            # Pares cotados contra USD na base (ex.: USDJPY, USDCAD, USDCHF): notional em USD = unidades * lote.

            notional = unidades * lote

        else:

            notional = posicao.preco_entrada * unidades * lote

        return notional * posicao.pnl_bps(preco) / 10000.0

    def _entrada_giro_bloqueada(self, ativo: str, payload: Dict[str, Any]) -> bool:
        """True se o Giro nao pode abrir pernas novas (as abertas seguem com alvo e stop)."""
        return bool(
            self.bloqueado
            or ativo in self.pausados
            or ativo in self._autocal_pausados_extremo
            or payload.get("bloqueado_por_comando")
            # "Operar" desligado no painel: a ponte publica robo_ativo=False.
            or not payload.get("robo_ativo", False)
        )

    async def _processar_giro(self, ativo: str, payload: Dict[str, Any]) -> None:

        """Scalper Renko: roda a cada tick, em paralelo a entrada principal."""

        if not self.giro.ativo:

            return

        await self._aplicar_giro_lab()
        if FILTRO_PERNA_MAIOR:
            px_g = float(payload.get("last") or payload.get("bid") or 0.0)
            _, info_macro = await self._tendencia_macro_permite(ativo, "COMPRA", px_g)
            dir_macro = str(info_macro.get("direcao") or "NEUTRO").upper()
            payload = {**payload, "tendencia_macro": dir_macro}
            pos_mae = self.abertas.get(ativo)
            if pos_mae and dir_macro in ("ALTA", "BAIXA"):
                lado_mae = str(
                    pos_mae.get("lado") if isinstance(pos_mae, dict) else getattr(pos_mae, "lado", "")
                    or ""
                ).upper()
                if (dir_macro == "ALTA" and lado_mae == "VENDA") or (dir_macro == "BAIXA" and lado_mae == "COMPRA"):
                    logger.warning(
                        "REVERSAO_MACRO ativo=%s: encerrando ordem mae %s contraria a tendencia %s",
                        ativo, lado_mae, dir_macro,
                    )
                    await self._fechar_telemetria(ativo)
        seguranca_giro = self._seguranca_usd_do_ativo(await self._ler_seguranca_usd(), ativo)

        mudou, comandos = self.giro.processar(
            ativo,
            payload,
            pausado=self._entrada_giro_bloqueada(ativo, payload) or self._fora_janela_b3_entrada(ativo),
            seguranca=seguranca_giro,
        )

        if mudou:

            await self._salvar_giro()

        if comandos and ENVIAR_MT5 and self._conta_giro_ok():

            simbodo = str(payload.get("simbodo") or ativo).strip().upper()

            self._enviar_comandos_giro_mt5(simbodo, comandos)

    def _conta_giro_ok(self) -> bool:

        """Mesma guarda de seguranca da entrada (nunca operar conta real)."""

        if self._conta_modo == 2 or self._conta_modo == "2":

            logger.warning(

                "giro BLOQUEADO: conta %s e REAL (modo=%s) - seguranca",

                self._conta_login, self._conta_modo,

            )

            return False

        demo = os.getenv("EXECUTOR_CONTA_DEMO", "").strip()

        if demo and str(self._conta_login) != demo:

            logger.warning(

                "giro BLOQUEADO: conta %s nao e a demo autorizada (%s)",

                self._conta_login, demo,

            )

            return False

        return True

    def _enviar_comandos_giro_mt5(self, simbodo: str, comandos: list[str]) -> bool:

        """Grava comandos GIRO_* no arquivo do EA e agenda ajustes de TP PM via MT5 API."""

        simbolo_norm = (simbodo or "").strip().upper()

        if simbolo_norm in ATIVOS_SEM_MT5:

            logger.warning(

                "giro para %s bloqueado: ativo nao existe no MT5", simbolo_norm

            )

            return False

        comandos_arq: list[str] = []

        ajustes_tp: list[tuple[str, float]] = []

        for cmd in comandos:

            if isinstance(cmd, str) and cmd.startswith("GIRO_TP_PM|"):

                partes = cmd.split("|")

                if len(partes) >= 3:

                    try:

                        ajustes_tp.append((partes[1].strip().upper(), float(partes[2])))

                    except (TypeError, ValueError):

                        pass

            else:

                comandos_arq.append(cmd + "|ID:" + uuid.uuid4().hex)

        for lado_tp, val_tp in ajustes_tp:

            if val_tp > 0:

                try:

                    asyncio.create_task(self._agendar_tp_giro_mt5(simbolo_norm, lado_tp, val_tp))

                except RuntimeError:

                    pass

        if not comandos_arq:

            return bool(ajustes_tp)

        nome = _nome_arquivo_ativo(simbodo)

        caminho = os.path.join(DIR_MT5_ARQUIVOS, f"ponte_cmd_{nome}.txt")

        temporario = caminho + ".tmp"

        try:

            os.makedirs(DIR_MT5_ARQUIVOS, exist_ok=True)

            existentes = ""

            pendentes: set[str] = set()

            if os.path.isfile(caminho):

                try:

                    with open(caminho, "r", encoding="utf-8") as arq_ant:

                        existentes = arq_ant.read().strip()

                except OSError:

                    existentes = ""

            for linha_p in (existentes.splitlines() if existentes else []):

                base = linha_p.strip()

                if not base:

                    continue

                if "|ID:" in base:

                    base = base.split("|ID:", 1)[0]

                pendentes.add(base)

            filtrados: list[str] = []

            for cmd in comandos_arq:

                base = cmd.split("|ID:", 1)[0]

                if base in pendentes:

                    logger.info("-> MT5 GIRO %s: comando ja pendente, ignorado: %s", simbodo, base)

                    continue

                pendentes.add(base)

                filtrados.append(cmd)

            comandos_arq = filtrados

            if not comandos_arq and not ajustes_tp:

                return False

            conteudo = (existentes + "\n" if existentes else "")

            if comandos_arq:

                conteudo += "\n".join(comandos_arq) + "\n"

            with open(temporario, "w", encoding="utf-8") as arquivo:

                arquivo.write(conteudo)

            os.replace(temporario, caminho)

        except OSError as exc:

            logger.error("falha ao gravar comandos de giro em %s: %s", caminho, exc)

            return False

        logger.info("-> MT5 GIRO %s: %s", simbodo, " | ".join(comandos_arq))

        return True

    async def _agendar_tp_giro_mt5(self, ativo: str, lado: str, novo_tp: float) -> None:

        """Aguarda a ordem recem-enviada entrar no MT5 e sincroniza o TP unificado do Preco Medio."""

        await asyncio.sleep(0.8)

        await asyncio.to_thread(self._atualizar_tp_giro_mt5_sync, ativo, lado, novo_tp, self._tickets_sltp_manual)

    async def _salvar_giro(self) -> None:

        try:

            await self.redis.set(CHAVE_GIRO, json.dumps(self.giro.serializar()))

        except Exception as exc:

            logger.warning("nao consegui salvar estado do giro: %s", exc)

    async def _zerar_ativo(self, ativo: str) -> None:

        """Fecha a posicao aberta do ativo (operador) e envia ZERAR ao MT5."""

        ativo = (ativo or "").strip().upper()

        if self.giro.ativo:

            comandos_giro = self.giro.zerar(ativo)

            if ENVIAR_MT5 and self._conta_giro_ok():

                self._enviar_comandos_giro_mt5(ativo, comandos_giro)

            await self._salvar_giro()

        posicao = self.abertas.get(ativo)

        if posicao is not None:

            preco = posicao.preco_ultimo or posicao.preco_entrada

            pnl = posicao.pnl_bps(preco)

            resultado = "ACERTO" if pnl > 0 else ("ERRO" if pnl < 0 else "EXPIRADO")

            await self._fechar(posicao, resultado, preco, "zerar_operador")

            # Nao reabre no mesmo episodio de absorcao nem antes do cooldown.

            self._em_absorcao.add(ativo)

            self.ultima_entrada[ativo] = asyncio.get_running_loop().time()

        if ENVIAR_MT5:

            simbodo = ativo

            if _enviar_zerar_mt5(simbodo):

                logger.info("zerar operador: ZERAR enviado ao MT5 para %s", ativo)

        pos_tend = self.abertas_tendencia.pop(ativo, None)
        if pos_tend is not None:
            if ENVIAR_MT5 and pos_tend.ticket and int(pos_tend.ticket) > 0:
                await asyncio.to_thread(
                    self._fechar_ticket_mt5_sync, ativo, int(pos_tend.ticket), "zerar_operador"
                )
            await self._salvar_tendencia_nova()

        logger.warning(
            "ZERAR manual ativo=%s posicao_aberta=%s tendencia_aberta=%s",
            ativo, posicao is not None, pos_tend is not None,
        )

    @staticmethod
    def _ativo_da_posicao(posicao: Dict[str, Any]) -> str:
        return str(posicao.get("simbolo") or posicao.get("ativo") or "").strip().upper()

    async def _panico(self) -> Dict[str, Any]:
        """Bloqueia entradas e zera tudo: ordem mae, Giro e manuais, com conferencia no MT5."""
        self.bloqueado = True
        erros: List[str] = []
        try:
            await self.redis.set(CHAVE_BLOQUEIO_PANICO, _agora().isoformat())
        except Exception as exc:
            erros.append(f"bloqueio nao persistido: {exc}")

        alvos = set(self.abertas) | set(self.abertas_tendencia)
        for sym, estado in self.giro.ativos.items():
            if estado.get("giro") or (estado.get("hedge") or {}).get("abertas"):
                alvos.add(sym)

        restantes: Optional[int] = None
        # Segunda passada cobre ordem que estava em voo quando o panico chegou.
        for _ in range(2):
            if ENVIAR_MT5:
                dados = await asyncio.to_thread(self._ler_mt5)
                if dados is not None:
                    alvos |= {self._ativo_da_posicao(p) for p in (dados.get("posicoes") or [])}
            alvos.discard("")
            for sym in sorted(alvos):
                try:
                    await self._zerar_ativo(sym)
                except Exception as exc:
                    erros.append(f"{sym}: {exc}")
                if ENVIAR_MT5:
                    res = await asyncio.to_thread(self._zerar_manual_ativo_mt5_sync, sym)
                    if res.get("erro"):
                        erros.append(f"{sym} manual: {res['erro']}")
            if not ENVIAR_MT5:
                restantes = len(self.abertas)
                break
            # Pendentes manuais podem existir em ativo sem posicao aberta.
            res = await asyncio.to_thread(self._cancelar_todas_pendentes_mt5_sync)
            if res.get("erro"):
                erros.append(f"pendentes: {res['erro']}")
            await asyncio.sleep(PANICO_ESPERA_S)
            dados = await asyncio.to_thread(self._ler_mt5)
            if dados is None:
                restantes = None
                continue
            await self.redis.set(CHAVE_MT5_POSICOES, json.dumps(dados))
            posicoes = dados.get("posicoes") or []
            restantes = len(posicoes)
            if restantes == 0:
                break
            alvos = set()
        ok = restantes == 0
        logger.warning("PANICO: bloqueado; ok=%s restantes=%s erros=%s", ok, restantes, erros)
        return {"ok": ok, "bloqueado": True, "restantes": restantes, "erros": erros}

    async def _fechar_telemetria(self, ativo: str) -> Dict[str, Any]:
        """Encerra somente a posicao de Telemetria do ativo (sem tocar nas pernas do Giro Hedge)."""
        ativo = (ativo or "").strip().upper()
        if not ativo:
            return {"ok": False, "erro": "Ativo invalido"}

        posicao = self.abertas.get(ativo)
        fechou_sim = False
        if posicao is not None:
            preco = posicao.preco_ultimo or posicao.preco_entrada
            pnl = posicao.pnl_bps(preco)
            resultado = "ACERTO" if pnl > 0 else ("ERRO" if pnl < 0 else "EXPIRADO")
            await self._fechar(posicao, resultado, preco, "zerar_operador")
            self._em_absorcao.add(ativo)
            self.ultima_entrada[ativo] = asyncio.get_running_loop().time()
            fechou_sim = True

        enviou_mt5 = False
        if ENVIAR_MT5:
            lado_tel = posicao.lado if posicao is not None else None
            tk_tel = posicao.ticket if posicao is not None else None
            res_mt5 = await asyncio.to_thread(self._fechar_lado_telemetria_mt5_sync, ativo, lado_tel, tk_tel)
            enviou_mt5 = bool(res_mt5.get("ok"))
            if enviou_mt5:
                logger.info("fechar telemetria: fechado no MT5 %s lado=%s ticket=%s", ativo, lado_tel or "TODOS_TEL", tk_tel or "-")

        if not fechou_sim and not enviou_mt5:
            return {"ok": False, "erro": f"Nenhuma posicao de Telemetria aberta em {ativo}"}

        logger.warning("FECHAR_TELEMETRIA manual ativo=%s sim=%s mt5=%s", ativo, fechou_sim, enviou_mt5)
        return {"ok": True, "ativo": ativo, "fechou_sim": fechou_sim, "enviou_mt5": enviou_mt5}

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

        if payload.get("pausado_por_operador"):

            return "pausado_operador"

        return "ativo_nao_autorizado"

    def _stop_macd_zero(self, ativo: str, lado: str, payload: Dict[str, Any]) -> Optional[float]:
        """Stop de seguranca: MACD_STOP_TICKS blocos Renko alem do candle do sinal."""
        barra = payload.get("bar1m_prev")
        if not isinstance(barra, dict):
            barra = payload.get("bar1m")
        if not isinstance(barra, dict):
            return None
        try:
            point = float(payload.get("point") or 0.0)
        except (TypeError, ValueError):
            return None
        if point <= 0.0:
            return None
        brick = 0.0
        try:
            brick = float(self.giro.blocos_custom.get(str(ativo).upper()) or 0.0)
        except (TypeError, ValueError):
            brick = 0.0
        unidade = brick if brick > 0.0 else point
        ticks = MACD_STOP_TICKS * unidade
        try:
            if lado == "COMPRA":
                base = float(barra.get("l"))
                return (base - ticks) if base > 0.0 else None
            base = float(barra.get("h"))
            return (base + ticks) if base > 0.0 else None
        except (TypeError, ValueError):
            return None

    async def _abrir_macd_zero(
        self,
        ativo: str,
        lado: str,
        payload: Dict[str, Any],
        hist_ref: float,
        barra_t: Optional[int],
    ) -> None:
        """Abre posicao MACD sem TP, com stop de seguranca no candle do sinal."""
        stop_preco = self._stop_macd_zero(ativo, lado, payload)
        logger.info(
            "MACD_ZERO ativo=%s lado=%s hist=%.4f barra=%s stop_seguranca=%s",
            ativo, lado, hist_ref, barra_t,
            f"{stop_preco:.2f}" if stop_preco is not None else "-",
        )
        contexto = {
            "ativo": ativo,
            "lado": lado,
            "lado_original": lado,
            "sinal_invertido": False,
            "origem": "MACD_ZERO",
            "sem_alvo": True,
            "lote": MACD_ZERO_LOTE if MACD_ZERO_LOTE > 0 else None,
            "stop_preco": stop_preco,
            "features": {
                "origem": "MACD_ZERO",
                "macd": payload.get("macd"),
                "macd_sinal": payload.get("macd_sinal"),
                "direcao_macd": hist_ref,
                "barra_t": barra_t,
            },
            "delta": float(payload.get("delta") or 0.0),
            "imbalance": float(payload.get("imbalance") or 0.0),
            "volume_agredido": float(payload.get("volume_agredido") or 0.0),
            "amplitude_bps": float(payload.get("amplitude_bps") or 0.0),
            "regime": payload.get("regime"),
        }
        await self._abrir(ativo, lado, payload, contexto)

    async def _processar_macd_zero(self, ativo: str, payload: Dict[str, Any]) -> None:
        """Entrada a mercado pela linha zero do MACD (histograma direcao_macd).

        Usa o fechamento de cada bloco Renko do ativo (renko_tijolo_idx) como referencia,
        com fallback para bar1m caso nao venha no payload.
        Ativos definidos por EXECUTOR_MACD_ZERO_ATIVOS (padrao BTCUSD).
        """
        if ativo not in MACD_ZERO_ATIVOS:
            return
        hist_raw = payload.get("direcao_macd")
        if hist_raw is None:
            return
        try:
            hist = float(hist_raw)
        except (TypeError, ValueError):
            return

        ref_id = None
        if payload.get("renko_tijolo_idx") is not None:
            try:
                ref_id = int(payload["renko_tijolo_idx"])
            except (TypeError, ValueError):
                ref_id = None
        if ref_id is None:
            barra = payload.get("bar1m")
            if isinstance(barra, dict) and barra.get("t") is not None:
                try:
                    ref_id = int(barra["t"])
                except (TypeError, ValueError):
                    ref_id = None
        if ref_id is None:
            try:
                ref_id = int(payload.get("ts_unix") or time.time()) // 60
            except (TypeError, ValueError):
                return

        anterior = self._macd_zero_minuto.get(ativo)
        hist_anterior = self._macd_zero_hist.get(ativo)
        self._macd_zero_minuto[ativo] = ref_id
        self._macd_zero_hist[ativo] = hist
        if anterior is None or hist_anterior is None or ref_id == anterior:
            return

        # Guarda o histograma do fechamento do bloco anterior para a saida confirmada.
        self._macd_hist_fechado[ativo] = hist_anterior

        if hist_anterior > 0.0:
            lado = "COMPRA"
        elif hist_anterior < 0.0:
            lado = "VENDA"
        else:
            return

        agora_mono = asyncio.get_running_loop().time()
        bloq = self._bloqueio_manual_lado.get(ativo)
        if bloq:
            lado_bloq, ate_bloq = bloq
            if agora_mono >= ate_bloq:
                self._bloqueio_manual_lado.pop(ativo, None)
            elif lado == lado_bloq:
                if self._deve_logar(ativo, "macd_zero_bloqueio_manual"):
                    logger.info(
                        "IGNORADO ativo=%s estrategia=MACD_ZERO motivo=bloqueio_manual lado=%s",
                        ativo, lado,
                    )
                return
        if lado == "COMPRA" and hist <= 0.0:
            return
        if lado == "VENDA" and hist >= 0.0:
            return
        if MACD_HIST_MIN_BPS > 0.0 and (
            abs(hist_anterior) < MACD_HIST_MIN_BPS or abs(hist) < MACD_HIST_MIN_BPS
        ):
            if self._deve_logar(ativo, "macd_zero_hist_fraco"):
                logger.info(
                    "IGNORADO ativo=%s estrategia=MACD_ZERO motivo=hist_fraco hist_ant=%.4f hist=%.4f min=%.4f",
                    ativo, hist_anterior, hist, MACD_HIST_MIN_BPS,
                )
            return
        if MACD_HIST_MAX_BPS > 0.0 and (
            abs(hist_anterior) > MACD_HIST_MAX_BPS or abs(hist) > MACD_HIST_MAX_BPS
        ):
            if self._deve_logar(ativo, "macd_zero_hist_forte"):
                logger.info(
                    "IGNORADO ativo=%s estrategia=MACD_ZERO motivo=hist_forte hist_ant=%.4f hist=%.4f max=%.4f",
                    ativo, hist_anterior, hist, MACD_HIST_MAX_BPS,
                )
            return
        if ativo in self.abertas or ativo in self.pausados or ativo in self._autocal_pausados_extremo or self._fora_janela_b3_entrada(ativo) or self._fora_janela_macd_entrada():
            return
        if not payload.get("pode_operar"):
            if self._deve_logar(ativo, "macd_zero_sem_permissao"):
                logger.info("IGNORADO ativo=%s estrategia=MACD_ZERO motivo=sem_permissao", ativo)
            return

        if FILTRO_PERNA_MAIOR:
            px_mac = float(payload.get("last") or payload.get("bid") or 0.0)
            ok_macro, info_macro = await self._tendencia_macro_permite(ativo, lado, px_mac)
            if not ok_macro:
                if self._deve_logar(ativo, "macd_zero_contra_perna_maior"):
                    logger.info(
                        "IGNORADO ativo=%s estrategia=MACD_ZERO motivo=contra_perna_maior lado=%s macro=%s (%s)",
                        ativo, lado, info_macro.get("direcao"), info_macro.get("motivo"),
                    )
                return

        # Ordem mae: nao depende do limite de contratos nem do estado do Giro.
        await self._abrir_macd_zero(ativo, lado, payload, hist_anterior, anterior)

    async def _processar_tick(self, ativo: str, payload: Dict[str, Any]) -> None:
        """Parte do tick que roda sempre: giro, posicoes, MACD e rastreadores."""
        if payload.get("conta") is not None:
            self._conta_login = payload.get("conta")
        if payload.get("conta_modo") is not None:
            self._conta_modo = payload.get("conta_modo")
        # Scalper Renko (giro) roda a cada tick e nao interfere na entrada.
        await self._processar_giro(ativo, payload)
        # Atualiza posicoes abertas com qualquer preco que chegue, mesmo sem sinal.
        await self._avaliar_posicoes(ativo, payload)
        # Entrada propria do MACD pela linha zero (BTCUSD por padrao).
        await self._processar_macd_zero(ativo, payload)
        # Estrategia dedicada TENDENCIA_NOVA (acompanhamento de perna macro do inicio a reversao).
        await self._processar_tendencia_nova(ativo, payload)
        # Grava o caminho de todos os sinais em andamento deste ativo.
        self._amostrar_rastreadores(ativo, payload)

    @staticmethod
    def _montar_contexto(
        ativo: str, payload: Dict[str, Any], absorcao: Dict[str, Any], lado: str, lado_original: str, invertido: bool
    ) -> Dict[str, Any]:
        """Contexto da abertura: features do sinal e numeros da telemetria."""
        features = {
            "score": absorcao.get("score"),
            "score_detalhe": absorcao.get("score_detalhe"),
            "vol_ratio": absorcao.get("vol_ratio"),
            "imbalance_medio": absorcao.get("imbalance_medio"),
            "amplitude_bps": absorcao.get("amplitude_bps"),
            "spread_bps": absorcao.get("spread_bps"),
            "confirmacao_preco": absorcao.get("confirmacao_preco"),
            "sem_book": absorcao.get("sem_book"),
            "tendencia_m1": absorcao.get("tendencia_m1"),
            "tendencia_m5": absorcao.get("tendencia_m5"),
            "atr_m1_bps": absorcao.get("atr_m1_bps"),
            "atr_ratio": absorcao.get("atr_ratio"),
            "dist_vwap_bps": absorcao.get("dist_vwap_bps"),
            "vwap_z": absorcao.get("vwap_z"),
            "pos_faixa_60m": absorcao.get("pos_faixa_60m"),
            "corr_b3_par": absorcao.get("corr_b3_par"),
            "corr_b3_status": absorcao.get("corr_b3_status"),
            "corr_b3_var_bps": absorcao.get("corr_b3_var_bps"),
            "corr_b3_delta_liq": absorcao.get("corr_b3_delta_liq"),
            "corr_b3_ajuste": absorcao.get("corr_b3_ajuste"),
        }
        return {
            "ativo": ativo,
            "lado": lado,
            "lado_original": lado_original,
            "sinal_invertido": invertido,
            "features": features,
            "delta": float(absorcao.get("delta") or 0.0),
            "imbalance": float(absorcao.get("imbalance") or 0.0),
            "volume_agredido": float(absorcao.get("volume_agredido") or 0.0),
            "amplitude_bps": float(absorcao.get("amplitude_bps") or 0.0),
            "regime": payload.get("regime"),
        }

    def _registrar_recusa(
        self,
        ativo: str,
        payload: Dict[str, Any],
        lado_original: str,
        lado: str,
        invertido: bool,
        features: Dict[str, Any],
        motivo: str,
    ) -> None:
        """Grava o caminho do sinal recusado (exceto fora de sessao) e loga com limite."""
        # Fora da sessao o sinal nunca vira operacao: nao gasta arquivo.
        if motivo != "fora_horario_b3":
            self._iniciar_rastreador(
                ativo, lado_original, _preco_de_entrada(payload, lado), "recusado", motivo,
                lado_executado=lado, sinal_invertido=invertido, features=features,
            )
        if self._deve_logar(ativo, f"{motivo}|{lado}"):
            logger.info("IGNORADO ativo=%s lado=%s motivo=%s", ativo, lado, motivo)

    async def _filtrar_entrada(
        self,
        ativo: str,
        payload: Dict[str, Any],
        lado_original: str,
        lado: str,
        invertido: bool,
        features: Dict[str, Any],
    ) -> bool:
        """True se a entrada pode seguir; senao registra a recusa e devolve False."""
        # Recusas por estado temporario NAO consomem o episodio: se o cooldown
        # expirar (ou a posicao fechar) ainda dentro da absorcao, a entrada
        # acontece. O log e limitado a uma linha a cada 10 s por ativo.
        if ativo in self.abertas:
            self._registrar_recusa(ativo, payload, lado_original, lado, invertido, features, "posicao_aberta")
            return False
        config = await self._ler_config()
        try:
            max_pos = int(config.get("max_posicoes_abertas") or 0)
        except (TypeError, ValueError):
            max_pos = 0
        if max_pos > 0 and len(self.abertas) >= max_pos:
            self._registrar_recusa(ativo, payload, lado_original, lado, invertido, features, "max_posicoes_abertas")
            return False
        _, _, cooldown_s = await self._resolver_parametros(ativo)
        agora_mono = asyncio.get_running_loop().time()
        # Se houve stop recente e o sinal atual e do LADO OPOSTO, usa cooldown reduzido
        # (captura a virada de tendencia sem abrir mao dos 900s de trava no mesmo lado perdedor).
        ultimo_stop = self._ultimo_stop_lado.get(ativo)
        eh_lado_oposto_pos_stop = (
            COOLDOWN_LADO_OPOSTO_S > 0 and ultimo_stop is not None and ultimo_stop[0] != lado
        )
        faltam_cd = 0.0
        if eh_lado_oposto_pos_stop:
            faltam_cd = max(0.0, COOLDOWN_LADO_OPOSTO_S - (agora_mono - ultimo_stop[1]))
        else:
            if ativo in self.ultima_entrada:
                faltam_cd = max(faltam_cd, cooldown_s - (agora_mono - self.ultima_entrada[ativo]))
            if ativo in self._cooldown_ate:
                faltam_cd = max(faltam_cd, self._cooldown_ate[ativo] - agora_mono)
        if faltam_cd > 0:
            self._registrar_recusa(ativo, payload, lado_original, lado, invertido, features, "cooldown")
            return False
        if BLOQUEIO_MESMO_LADO_STOP_S > 0 and ativo in self._ultimo_stop_lado:
            lado_stop, ts_stop = self._ultimo_stop_lado[ativo]
            if lado == lado_stop and BLOQUEIO_MESMO_LADO_STOP_S - (agora_mono - ts_stop) > 0:
                self._registrar_recusa(ativo, payload, lado_original, lado, invertido, features, "mesmo_lado_pos_stop")
                return False
        return True

    @staticmethod
    def _macd_contrario(lado: str, payload: Dict[str, Any]) -> bool:
        """True se o histograma MACD atual manda o lado oposto ao da entrada."""
        hist_raw = payload.get("direcao_macd")
        if hist_raw is None:
            return False
        try:
            hist = float(hist_raw)
        except (TypeError, ValueError):
            return False
        return (lado == "COMPRA" and hist <= 0.0) or (lado == "VENDA" and hist >= 0.0)

    async def processar(self, payload: Dict[str, Any]) -> None:
        if self.bloqueado:
            # Vale mesmo que a ponte ainda publique ticks de antes do panico.
            payload = {**payload, "pode_operar": False, "bloqueado_por_comando": True}
        ativo = str(payload.get("ativo") or "").strip().upper()
        if not ativo:
            return
        if ATIVOS and ativo not in ATIVOS:
            return
        await self._processar_tick(ativo, payload)
        if not ABSORCAO_ATIVA:
            return
        absorcao = payload.get("absorcao")
        if not isinstance(absorcao, dict) or not absorcao.get("lado"):
            self._em_absorcao.discard(ativo)
            return
        if ativo in self._em_absorcao:
            return  # ja decidimos nesta absorcao; espera ela sumir e voltar
        if ativo in self.pausados or ativo in self._autocal_pausados_extremo:
            if self._deve_logar(ativo, "pausado_operador"):
                logger.info("IGNORADO ativo=%s motivo=pausado_operador", ativo)
            return
        lado_original = str(absorcao["lado"]).upper()
        lado, invertido = _resolver_lado_execucao(ativo, lado_original)
        contexto = self._montar_contexto(ativo, payload, absorcao, lado, lado_original, invertido)
        features = contexto["features"]
        if MACD_BLOQUEAR_CONTRARIO and self._macd_contrario(lado, payload):
            if self._deve_logar(ativo, f"macd_contrario|{lado}"):
                logger.info(
                    "IGNORADO ativo=%s lado=%s motivo=macd_contrario hist=%s",
                    ativo, lado, payload.get("direcao_macd"),
                )
            return
        if not payload.get("pode_operar"):
            self._em_absorcao.add(ativo)
            motivo = self._motivo_de_recusa(payload)
            self._registrar_recusa(ativo, payload, lado_original, lado, invertido, features, motivo)
            logger.info(
                "IGNORADO ativo=%s lado=%s motivo=%s dentro_horario=%s robo_ativo=%s autorizados=%s",
                ativo, lado, motivo,
                payload.get("dentro_horario"), payload.get("robo_ativo"), payload.get("ativos_autorizados"),
            )
            # Ignorados nao sao persistidos no historico de operacoes (ruido).
            return
        if self._fora_janela_b3_entrada(ativo):
            if self._deve_logar(ativo, "b3_pos_horario_limite"):
                logger.info("IGNORADO ativo=%s lado=%s motivo=b3_pos_horario_limite", ativo, lado)
            return
        if not await self._filtrar_entrada(ativo, payload, lado_original, lado, invertido, features):
            return
        if FILTRO_PERNA_MAIOR:
            px_tel = float(payload.get("last") or payload.get("bid") or 0.0)
            ok_macro, info_macro = await self._tendencia_macro_permite(ativo, lado, px_tel)
            if not ok_macro:
                if self._deve_logar(ativo, "telemetria_contra_perna_maior"):
                    logger.info(
                        "IGNORADO ativo=%s estrategia=TELEMETRIA motivo=contra_perna_maior lado=%s macro=%s (%s)",
                        ativo, lado, info_macro.get("direcao"), info_macro.get("motivo"),
                    )
                return

        self._em_absorcao.add(ativo)
        await self._abrir(ativo, lado, payload, contexto)

    @staticmethod
    def _fora_janela_b3_entrada(ativo: str, agora_dt: Optional[datetime] = None) -> bool:
        """Bloqueia novas entradas na B3 apos o horario limite BRT (padrao 12:45).

        Auditoria de 3.052 trades mostrou que WING27 e WDOF27 concentram o lucro
        pela manha e devolvem apos 13:00 BRT. Posicoes ja abertas continuam sendo
        gerenciadas normalmente. Desative com EXECUTOR_B3_HORA_LIMITE_ENTRADA=0.
        """
        sym = str(ativo or "").strip().upper()
        if not sym.startswith(("WIN", "WDO", "IND", "DOL")):
            return False
        cfg = os.getenv("EXECUTOR_B3_HORA_LIMITE_ENTRADA", "12:45").strip().lower()
        dt = agora_dt if agora_dt is not None else datetime.now(TZ_BRT)
        cfg_zerar = os.getenv("EXECUTOR_B3_ZERAR_HORA", "18:00").strip().lower()
        if cfg_zerar not in ("", "0", "off", "false", "nao", "no") and ":" in cfg_zerar:
            try:
                zh, zm = [int(x) for x in cfg_zerar.split(":", 1)]
                if (dt.hour, dt.minute) >= (zh, zm):
                    return True
            except Exception:
                pass
        if cfg in ("", "0", "off", "false", "nao", "no"):
            return False
        try:
            hh, mm = [int(x) for x in cfg.split(":", 1)]
        except Exception:
            hh, mm = 12, 45
        return (dt.hour, dt.minute) >= (hh, mm)

    @staticmethod
    def _fora_janela_macd_entrada(agora_dt: Optional[datetime] = None) -> bool:
        """Bloqueia novas entradas de MACD_ZERO fora da janela BRT (ex.: 08:00-20:00).

        Posicoes abertas continuam sendo gerenciadas normalmente.
        Vazio ou '0' desativa o filtro (opera 24h).
        """
        cfg = os.getenv("EXECUTOR_MACD_JANELA_BRT", "").strip().lower()
        if cfg in ("", "0", "off", "false", "nao", "no"):
            return False
        if "-" not in cfg:
            return False
        try:
            ini_s, fim_s = [p.strip() for p in cfg.split("-", 1)]
            h_ini, m_ini = [int(x) for x in ini_s.split(":", 1)]
            h_fim, m_fim = [int(x) for x in fim_s.split(":", 1)]
        except Exception:
            return False
        dt = agora_dt if agora_dt is not None else datetime.now(TZ_BRT)
        atual = (dt.hour, dt.minute)
        ini = (h_ini, m_ini)
        fim = (h_fim, m_fim)
        if ini <= fim:
            return not (ini <= atual < fim)
        # Janela que cruza meia-noite (ex.: 20:00-06:00)
        return not (atual >= ini or atual < fim)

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

        stop_bps, alvo_bps, cooldown_s = await self._resolver_parametros(ativo)

        if MAX_SPREAD_FRACAO_STOP > 0 and bid > 0 and ask > bid:
            mid = (bid + ask) / 2.0
            spread_bps = (ask - bid) / mid * 10000.0
            limite_spread = stop_bps * MAX_SPREAD_FRACAO_STOP
            if spread_bps > limite_spread:
                if self._deve_logar(ativo, f"spread_alto|{lado}"):
                    logger.info(
                        "IGNORADO ativo=%s lado=%s motivo=spread_alto (spread=%.2fbps > limite=%.2fbps)",
                        ativo,
                        lado,
                        spread_bps,
                        limite_spread,
                    )
                return

        sinal = 1.0 if lado == "COMPRA" else -1.0
        sem_alvo = bool(contexto.get("sem_alvo"))
        stop_custom = contexto.get("stop_preco")
        stop_preco_custom = None
        if stop_custom is not None:
            try:
                stop_preco_custom = float(stop_custom)
            except (TypeError, ValueError):
                stop_preco_custom = None
        if stop_preco_custom is not None and stop_preco_custom > 0.0 and (
            (lado == "COMPRA" and stop_preco_custom < preco)
            or (lado == "VENDA" and stop_preco_custom > preco)
        ):
            stop_inicial = _arredondar_tick_b3(ativo, stop_preco_custom)
            distancia_stop = abs(preco - stop_inicial)
            stop_bps_ordem = distancia_stop / preco * 10000.0 if preco > 0 else stop_bps
        else:
            distancia_stop = _bps(preco, stop_bps)
            stop_inicial = _arredondar_tick_b3(ativo, preco - sinal * distancia_stop)
            stop_bps_ordem = stop_bps

        if sem_alvo:
            alvo_inicial = 0.0
            alvo_bps_ordem = 0.0
        else:
            distancia_alvo = _bps(preco, alvo_bps)
            alvo_inicial = _arredondar_tick_b3(ativo, preco + sinal * distancia_alvo)
            alvo_bps_ordem = alvo_bps

        # Referencia para mfe/mae e caminho: o preco que a posicao receberia

        # ao fechar agora (bid na compra, ask na venda), nao o de entrada.

        preco_referencia = _preco_de_saida(payload, lado) or preco

        lote_custom = None
        try:
            if contexto.get("lote") is not None:
                lote_custom = float(contexto.get("lote"))
        except (TypeError, ValueError):
            lote_custom = None

        posicao = PosicaoSimulada(

            ativo=ativo,

            lado=lado,

            preco_entrada=preco,

            stop=stop_inicial,

            alvo=alvo_inicial,

            aberto_em=_agora().isoformat(),

            aberto_monotonic=asyncio.get_running_loop().time(),

            delta=contexto["delta"],

            imbalance=contexto["imbalance"],

            regime=contexto["regime"],

            preco_ultimo=preco_referencia,

            melhor_preco=preco_referencia,

            pior_preco=preco_referencia,

            origem=str(contexto.get("origem") or "ABSORCAO"),

            lote=lote_custom if lote_custom and lote_custom > 0 else None,

            lote_inicial=float(lote_custom) if lote_custom and lote_custom > 0 else 0.0,

        )

        enviado_mt5 = False

        lote_mt5: Optional[float] = None

        resultado_mt5: Optional[Dict[str, Any]] = None

        if ENVIAR_MT5:

            simbodo = str(payload.get("simbodo") or ativo).strip().upper()

            # Guarda de seguranca: nunca enviar ordem se a conta conectada for REAL.

            conta_modo = payload.get("conta_modo")

            conta_login = payload.get("conta")

            if conta_modo == 2 or conta_modo == "2":

                logger.warning(

                    "ordem para %s BLOQUEADA: conta %s e REAL (modo=%s) - seguranca",

                    simbodo, conta_login, conta_modo,

                )

                enviado_mt5 = False

            elif os.getenv("EXECUTOR_CONTA_DEMO", "").strip() and str(conta_login) != os.getenv("EXECUTOR_CONTA_DEMO", "").strip():

                logger.warning(

                    "ordem para %s BLOQUEADA: conta %s nao e a demo autorizada (%s)",

                    simbodo, conta_login, os.getenv("EXECUTOR_CONTA_DEMO"),

                )

                enviado_mt5 = False

            else:

                point = float(payload.get("point") or 0.0)

                lote_mt5 = lote_custom if lote_custom and lote_custom > 0 else await self._lote_para_ativo(simbodo)
                comando_mt5: Optional[str] = None

                async with self._ordem_lock:

                    futuro = asyncio.get_running_loop().create_future()

                    self._ordem_futuro = futuro

                    self._ordem_esperada = (

                        "COMPRA" if lado == "COMPRA" else "VENDA",

                        round(float(lote_mt5), 2),

                    )

                    try:

                        self._ultima_tentativa_ordem = asyncio.get_running_loop().time()

                        comando_mt5 = _enviar_ordem_mt5(

                            simbodo,

                            lado,

                            posicao.preco_entrada,

                            stop_bps_ordem,

                            alvo_bps_ordem,

                            point,

                            lote=lote_mt5,

                        )

                        enviado_mt5 = comando_mt5 is not None

                        if enviado_mt5 and MT5_CONFIRMACAO_S > 0:

                            try:

                                resultado_mt5 = await asyncio.wait_for(

                                    asyncio.shield(futuro), timeout=MT5_CONFIRMACAO_S

                                )

                            except asyncio.TimeoutError:

                                resultado_mt5 = None

                    finally:

                        self._ordem_futuro = None

                        self._ordem_esperada = None

                confirmado_mt5 = False

                if enviado_mt5 and resultado_mt5 is not None:

                    ok_mt5 = resultado_mt5.get("ok") is True or str(resultado_mt5.get("ok")).lower() == "true"

                    try:

                        retcode_mt5 = int(resultado_mt5.get("retcode") or 0)

                    except (TypeError, ValueError):

                        retcode_mt5 = 0

                    if ok_mt5 or retcode_mt5 in (10008, 10009):

                        confirmado_mt5 = True

                    else:

                        logger.warning(

                            "ORDEM RECUSADA pelo MT5 ativo=%s %s lote=%s comando=%s retcode=%s; entrada nao registrada",

                            ativo, lado, lote_mt5, resultado_mt5.get("comando"), retcode_mt5,

                        )

                        if comando_mt5:

                            _cancelar_comando_pendente_mt5(simbodo, comando_mt5)

                        return

                if not confirmado_mt5:

                    if enviado_mt5:

                        logger.warning(

                            "MT5 sem confirmacao de execucao para %s %s em %.1fs; entrada NAO registrada",

                            simbodo, lado, MT5_CONFIRMACAO_S,

                        )

                        if comando_mt5 and _cancelar_comando_pendente_mt5(simbodo, comando_mt5):

                            logger.info("comando pendente removido do arquivo: %s %s", simbodo, comando_mt5)

                    else:

                        logger.warning("ordem para %s %s nao enviada ao MT5; entrada nao registrada", simbodo, lado)

                    return

                try:

                    ticket_mt5 = int(resultado_mt5.get("ticket") or 0) if resultado_mt5 else 0

                except (TypeError, ValueError):

                    ticket_mt5 = 0

                if ticket_mt5 > 0:

                    posicao.ticket = ticket_mt5

        self.abertas[ativo] = posicao

        self.ultima_entrada[ativo] = posicao.aberto_monotonic

        self.estatisticas["entradas"] += 1

        posicao.rastreador_id = self._iniciar_rastreador(
            ativo,
            contexto.get("lado_original") or lado,
            preco,
            "entrada",
            lado_executado=lado,
            sinal_invertido=bool(contexto.get("sinal_invertido")),
            features=contexto.get("features"),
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

                "stop_bps": stop_bps_ordem,

                "alvo_bps": alvo_bps_ordem,

                "cooldown_s": cooldown_s,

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

        lado_executado: Optional[str] = None,

        sinal_invertido: bool = False,

        features: Optional[Dict[str, Any]] = None,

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

            lado_executado=lado_executado or lado,

            sinal_invertido=bool(sinal_invertido),

            features=features,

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

        await self._processar_parciais_manuais(ativo, payload)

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

        # Stop financeiro (operador): fecha quando o ganho em USD atinge o valor.

        config = await self._ler_config()

        try:

            stop_usd = float(config.get("stop_financeiro_usd") or 0.0)

        except (TypeError, ValueError):

            stop_usd = 0.0

        if stop_usd > 0:

            lote_pnl = posicao.lote or await self._lote_para_ativo(posicao.ativo)

            pnl_usd = self._pnl_usd(posicao, preco, lote=lote_pnl)

            if pnl_usd >= stop_usd:

                await self._fechar(posicao, "ACERTO", preco, "stop_financeiro")

                # Nao reabre no mesmo episodio de absorcao nem antes do cooldown.

                self._em_absorcao.add(ativo)

                self.ultima_entrada[ativo] = asyncio.get_running_loop().time()

                return

        # Stop pela linha zero do MACD (histograma direcao_macd):
        # compra fecha quando cruza para negativo; venda quando cruza para positivo.
        hist_macd = None
        try:
            if payload.get("direcao_macd") is not None:
                hist_macd = float(payload.get("direcao_macd"))
        except (TypeError, ValueError):
            hist_macd = None

        # Sai no nivel da ordem (como stop/limit de verdade), nao no preco do

        # tick: o pnl fica -STOP_BPS ou +GAIN_BPS e a taxa de acerto nao infla.

        # Com o trailing o stop pode estar acima da entrada; nesse caso a saida

        # fecha no preco do tick, que e o que o ZERAR faz no MT5.

        alvo_atingido = posicao.alvo > 0.0 and (

            preco >= posicao.alvo if posicao.lado == "COMPRA" else preco <= posicao.alvo

        )

        stop_atingido = (

            preco <= posicao.stop if posicao.lado == "COMPRA" else preco >= posicao.stop

        )

        hist_saida = self._macd_hist_fechado.get(ativo) if MACD_SAIDA_BARRA_FECHADA else hist_macd
        cruzou_zero_macd = (
            MACD_STOP_ZERO
            and hist_saida is not None
            and (
                (posicao.lado == "COMPRA" and hist_saida < 0.0)
                or (posicao.lado == "VENDA" and hist_saida > 0.0)
            )
        )

        if alvo_atingido:

            # Alvo e ordem limitada: fecha no nivel, sem slippage.

            await self._fechar(posicao, "ACERTO", posicao.alvo, "alvo", aplicar_slippage=False)

        elif stop_atingido:

            if posicao.breakeven_ativo or posicao.trailing_ativo:

                # Fecha no nivel do stop protetor (nao no tick com gap) para garantir o piso em USD.
                preco_protecao = posicao.stop if posicao.stop > 0 else preco

                pnl = posicao.pnl_bps(_com_slippage(posicao.lado, preco_protecao))

                resultado = "ACERTO" if pnl > 0 else ("ERRO" if pnl < 0 else "EXPIRADO")

                motivo_saida = posicao.motivo_protecao or ("breakeven" if posicao.breakeven_ativo else "trailing")

                if not posicao.motivo_protecao and posicao.breakeven_ativo:

                    # Se ja passou do nivel do break even via trailing, registra trailing; senao breakeven
                    s_be = 1.0 if posicao.lado == "COMPRA" else -1.0
                    gat_b3, prot_be = _parametros_be_b3(posicao.ativo)
                    if gat_b3 > 0:
                        nivel_be = _arredondar_tick_b3(posicao.ativo, posicao.preco_entrada + s_be * prot_be)
                        tol_be = 1e-6
                    else:
                        _, prot_bps = _parametros_be_fx(posicao.ativo)
                        nivel_be = posicao.preco_entrada + s_be * _bps(posicao.preco_entrada, prot_bps)
                        tol_be = max(1e-6, _bps(posicao.preco_entrada, 0.25))
                    motivo_saida = "breakeven" if abs(posicao.stop - nivel_be) <= tol_be else "trailing"

                await self._fechar(posicao, resultado, preco_protecao, motivo_saida)

            else:

                pnl_stop = posicao.pnl_bps(_com_slippage(posicao.lado, posicao.stop if posicao.stop > 0 else preco))
                res_stop = "ACERTO" if pnl_stop > 0 else ("EXPIRADO" if pnl_stop == 0 else "ERRO")
                await self._fechar(posicao, res_stop, posicao.stop, "stop")

        elif cruzou_zero_macd:

            pnl = posicao.pnl_bps(_com_slippage(posicao.lado, preco))
            resultado = "ACERTO" if pnl > 0 else ("ERRO" if pnl < 0 else "EXPIRADO")
            await self._fechar(posicao, resultado, preco, "macd_zero")

        else:

            parcial_ok = await self._processar_parciais(posicao, preco)
            trail_ok = await self._atualizar_trailing(posicao)
            if parcial_ok or trail_ok:

                await self._salvar_abertas()

                if trail_ok and ENVIAR_MT5:

                    asyncio.create_task(
                        asyncio.to_thread(
                            self._mover_stop_mt5_sync,
                            posicao.ativo,
                            posicao.lado,
                            posicao.stop,
                        )
                    )

    @staticmethod
    @_com_lock_mt5
    def _mover_stop_mt5_sync(ativo: str, lado: str, novo_stop: float) -> bool:

        """Move o SL fisico da posicao aberta no MT5 (100% travado em conta DEMO)."""

        if not ENVIAR_MT5 or novo_stop <= 0:

            return False

        try:

            import MetaTrader5 as mt5

        except ImportError:

            return False

        mt5_path = ExecutorSimulado._resolver_terminal_mt5()

        ok_init = mt5.initialize(path=mt5_path) if mt5_path else mt5.initialize()

        if not ok_init:

            return False

        try:

            conta = mt5.account_info()

            if conta is None:

                return False

            if int(getattr(conta, "trade_mode", 2)) == 2:

                logger.warning("SLTP BLOQUEADO: conta %s e REAL", getattr(conta, "login", "?"))

                return False

            conta_demo = os.getenv("EXECUTOR_CONTA_DEMO", "").strip()

            if conta_demo and str(conta.login) != conta_demo:

                logger.warning("SLTP BLOQUEADO: conta %s != DEMO %s", conta.login, conta_demo)

                return False

            sym = (ativo or "").strip().upper()

            posicoes = mt5.positions_get(symbol=sym) or []

            if not posicoes:

                return False

            tipo_esperado = 0 if lado == "COMPRA" else 1

            sinal = 1.0 if lado == "COMPRA" else -1.0

            sl_alvo_base = _arredondar_tick_b3(sym, float(novo_stop))

            movidas = 0

            for p in posicoes:

                if int(p.type) != tipo_esperado:

                    continue

                # Nunca alterar SL de pernas do Giro Hedge (tem magic proprio >= 20500000 / comentario GiroHedge)
                if "GIRO" in str(getattr(p, "comment", "") or "").upper() or int(getattr(p, "magic", 0)) >= 20500000:

                    continue

                sl_alvo = sl_alvo_base
                if _tick_size_b3(sym) <= 0:
                    sym_info = mt5.symbol_info(str(p.symbol))
                    digits = int(getattr(sym_info, "digits", 5) or 5) if sym_info is not None else 5
                    sl_alvo = round(float(novo_stop), digits)

                # So modifica se o novo stop for mais protetor que o SL atual da ordem no MT5
                if float(p.sl or 0.0) > 0 and (sl_alvo - float(p.sl)) * sinal <= 1e-9:

                    continue

                req = {
                    "action": mt5.TRADE_ACTION_SLTP,
                    "symbol": str(p.symbol),
                    "position": int(p.ticket),
                    "sl": float(sl_alvo),
                    "tp": float(p.tp or 0.0),
                }

                res = mt5.order_send(req)

                if res and int(getattr(res, "retcode", 0)) in (10009, 10008):

                    movidas += 1

                    logger.info(
                        "MT5 SLTP atualizado %s #%d -> sl=%.5f tp=%.5f",
                        sym, int(p.ticket), sl_alvo, float(p.tp or 0.0),
                    )

                else:

                    logger.warning(
                        "MT5 SLTP falhou %s #%d sl=%.5f: %s",
                        sym, int(p.ticket), sl_alvo, getattr(res, "comment", res),
                    )

            return movidas > 0

        finally:

            mt5.shutdown()

    @staticmethod
    @_com_lock_mt5
    def _atualizar_tp_giro_mt5_sync(
        ativo: str, lado: str, novo_tp: float, tickets_ignorados: Optional["set[int]"] = None
    ) -> int:

        """Unifica o TP fisico de todas as pernas GiroHedge de um lado no Preco Medio (100% conta DEMO)."""

        if not ENVIAR_MT5 or novo_tp <= 0:

            return 0

        try:

            import MetaTrader5 as mt5

        except ImportError:

            return 0

        mt5_path = ExecutorSimulado._resolver_terminal_mt5()

        ok_init = mt5.initialize(path=mt5_path) if mt5_path else mt5.initialize()

        if not ok_init:

            return 0

        try:

            conta = mt5.account_info()

            if conta is None:

                return 0

            if int(getattr(conta, "trade_mode", 2)) == 2:

                logger.warning("TP PM BLOQUEADO: conta %s e REAL", getattr(conta, "login", "?"))

                return 0

            conta_demo = os.getenv("EXECUTOR_CONTA_DEMO", "").strip()

            if conta_demo and str(conta.login) != conta_demo:

                logger.warning("TP PM BLOQUEADO: conta %s != DEMO %s", conta.login, conta_demo)

                return 0

            sym = (ativo or "").strip().upper()

            posicoes = mt5.positions_get(symbol=sym) or []

            if not posicoes:

                return 0

            tipo_esperado = 0 if lado == "COMPRA" else 1

            pernas_giro = [
                p for p in posicoes
                if int(p.type) == tipo_esperado
                and ("GIRO" in str(getattr(p, "comment", "") or "").upper() or int(getattr(p, "magic", 0)) >= 20500000)
            ]
            pernas_manuais = [
                p for p in posicoes
                if int(p.type) == tipo_esperado
                and int(getattr(p, "magic", 0)) == 0
                and "GIRO" not in str(getattr(p, "comment", "") or "").upper()
                and "PONTEMACB3" not in str(getattr(p, "comment", "") or "").upper()
            ]
            pernas = pernas_giro + pernas_manuais if pernas_giro else []

            if not pernas:

                return 0

            sym_info = mt5.symbol_info(str(pernas[0].symbol))

            digits = int(getattr(sym_info, "digits", 5) or 5) if sym_info is not None else 5

            tick_b3 = _tick_size_b3(sym)

            tp_alvo = _arredondar_tick_b3(sym, float(novo_tp)) if tick_b3 > 0 else round(float(novo_tp), digits)

            tol = max(tick_b3 * 0.5, 10 ** (-digits) * 0.5) if tick_b3 > 0 else max(10 ** (-digits) * 0.5, 1e-6)

            tk = mt5.symbol_info_tick(str(pernas[0].symbol))

            if tk is not None:

                if lado == "COMPRA" and tk.bid > 0 and tp_alvo <= tk.bid:

                    return 0

                if lado == "VENDA" and tk.ask > 0 and tp_alvo >= tk.ask:

                    return 0

            movidas = 0

            for p in pernas:

                if tickets_ignorados and int(p.ticket) in tickets_ignorados:

                    continue

                if abs(float(p.tp or 0.0) - tp_alvo) <= tol:

                    continue

                req = {
                    "action": mt5.TRADE_ACTION_SLTP,
                    "symbol": str(p.symbol),
                    "position": int(p.ticket),
                    "sl": float(p.sl or 0.0),
                    "tp": float(tp_alvo),
                }

                res = mt5.order_send(req)

                if res and int(getattr(res, "retcode", 0)) in (10009, 10008):

                    movidas += 1

                    logger.info(
                        "MT5 TP PM atualizado %s %s #%d -> tp=%.5f (%d pernas)",
                        sym, lado, int(p.ticket), tp_alvo, len(pernas),
                    )

                else:

                    logger.warning(
                        "MT5 TP PM falhou %s %s #%d tp=%.5f: %s",
                        sym, lado, int(p.ticket), tp_alvo, getattr(res, "comment", res),
                    )

            return movidas

        finally:

            mt5.shutdown()

    @staticmethod

    def _atualizar_trailing_legado(posicao: PosicaoSimulada) -> bool:

        """Aplica Break Even por pontos (B3: WIN 100->50 pts, WDO 4->2 pts) e Trailing Stop."""

        if posicao.melhor_preco is None:

            return False

        sinal = 1.0 if posicao.lado == "COMPRA" else -1.0

        lucro_pts = (posicao.melhor_preco - posicao.preco_entrada) * sinal

        alterou = False

        # 1) Break Even B3: atingiu gatilho -> protege lucro garantido acima da entrada
        gatilho_be, protecao_be = _parametros_be_b3(posicao.ativo)

        if gatilho_be > 0 and lucro_pts >= gatilho_be:

            stop_be = _arredondar_tick_b3(posicao.ativo, posicao.preco_entrada + sinal * protecao_be)

            if (stop_be - posicao.stop) * sinal > 1e-9:

                posicao.stop = stop_be

                posicao.breakeven_ativo = True

                posicao.trailing_ativo = True

                alterou = True

                logger.info(
                    "BREAK EVEN ATIVADO ativo=%s %s entrada=%.2f melhor=%.2f (+%.1f pts) -> stop=%.2f (+%.1f pts garantidos)",
                    posicao.ativo, posicao.lado, posicao.preco_entrada, posicao.melhor_preco,
                    lucro_pts, posicao.stop, protecao_be,
                )

        # 2) Trailing Stop por pontos na B3 (WIN: +120 pts segue a 40 pts; WDO: +5.0 pts segue a 2.0 pts)
        gatilho_ts, dist_ts = _parametros_ts_b3(posicao.ativo)

        if gatilho_ts > 0 and dist_ts > 0 and lucro_pts >= gatilho_ts:

            stop_ts = _arredondar_tick_b3(posicao.ativo, posicao.melhor_preco - sinal * dist_ts)

            if (stop_ts - posicao.stop) * sinal > 1e-9:

                posicao.stop = stop_ts

                posicao.trailing_ativo = True

                alterou = True

                logger.info(
                    "TRAILING STOP B3 ATUALIZADO ativo=%s %s entrada=%.2f melhor=%.2f (+%.1f pts) -> stop=%.2f (dist %.1f pts)",
                    posicao.ativo, posicao.lado, posicao.preco_entrada, posicao.melhor_preco,
                    lucro_pts, posicao.stop, dist_ts,
                )

        # 2b) Break Even e Trailing Stop em bps para Forex/Ouro (espelhando o padrao B3)
        lucro_bps = posicao.pnl_bps(posicao.melhor_preco)

        gat_be_fx, prot_be_fx = _parametros_be_fx(posicao.ativo)

        if gat_be_fx > 0 and lucro_bps >= gat_be_fx:

            stop_be_fx = round(posicao.preco_entrada + sinal * _bps(posicao.preco_entrada, prot_be_fx), 6)

            if (stop_be_fx - posicao.stop) * sinal > 1e-9:

                posicao.stop = stop_be_fx

                posicao.breakeven_ativo = True

                posicao.trailing_ativo = True

                alterou = True

                logger.info(
                    "BREAK EVEN FX ATIVADO ativo=%s %s entrada=%.5f melhor=%.5f (+%.1f bps) -> stop=%.5f (+%.1f bps garantidos)",
                    posicao.ativo, posicao.lado, posicao.preco_entrada, posicao.melhor_preco,
                    lucro_bps, posicao.stop, prot_be_fx,
                )

        gat_ts_fx, dist_ts_fx = _parametros_ts_fx(posicao.ativo)

        if gat_ts_fx > 0 and dist_ts_fx > 0 and lucro_bps >= gat_ts_fx:

            stop_ts_fx = round(posicao.melhor_preco - sinal * _bps(posicao.preco_entrada, dist_ts_fx), 6)

            passo_min = _bps(posicao.preco_entrada, TS_PASSO_MIN_BPS_FX) if posicao.trailing_ativo else 1e-9

            if (stop_ts_fx - posicao.stop) * sinal >= max(1e-9, passo_min):

                posicao.stop = stop_ts_fx

                posicao.trailing_ativo = True

                alterou = True

                logger.info(
                    "TRAILING STOP FX ATUALIZADO ativo=%s %s entrada=%.5f melhor=%.5f (+%.1f bps) -> stop=%.5f (dist %.1f bps)",
                    posicao.ativo, posicao.lado, posicao.preco_entrada, posicao.melhor_preco,
                    lucro_bps, posicao.stop, dist_ts_fx,
                )

        # 3) Trailing Stop percentual (fallback caso os modos por pontos/bps estejam zerados)
        if TRAILING_ATIVACAO > 0 and gatilho_ts <= 0 and gat_ts_fx <= 0:

            distancia_alvo = abs(posicao.alvo - posicao.preco_entrada)

            if distancia_alvo > 0 and lucro_pts >= TRAILING_ATIVACAO * distancia_alvo:

                novo_stop = _arredondar_tick_b3(
                    posicao.ativo,
                    posicao.melhor_preco - sinal * TRAILING_DISTANCIA * distancia_alvo,
                )

                if (novo_stop - posicao.stop) * sinal > 1e-9:

                    posicao.stop = novo_stop

                    posicao.trailing_ativo = True

                    alterou = True

        return alterou

    async def _estrutura_tendencia_nova(self, ativo: str, preco_atual: float = 0.0) -> Tuple[Dict[str, Any], float]:
        """Le velas M1 com cache curto (2s) e calcula estrutura ZigZag + brick efetivo."""
        sym = str(ativo or "").strip().upper()
        cache = getattr(self, "_tendencia_nova_cache", None)
        if cache is None:
            cache = {}
            self._tendencia_nova_cache = cache
        agora = asyncio.get_running_loop().time()
        item = cache.get(sym)
        if item and (agora - item[0]) < 2.0:
            return item[1], item[2]
        velas: List[Any] = []
        try:
            bruto = await self.redis.get(f"b3:historico:velas1m:{sym}")
            if bruto:
                dec = json.loads(bruto)
                if isinstance(dec, list):
                    velas = dec
        except Exception:
            pass
        brick = float((self.giro._spec_hedge_b3(sym, preco_atual) or {}).get("brick") or 1.0)
        estrutura = analisar_estrutura_tendencia(velas, brick, PERNA_MAIOR_BRICKS, preco_atual)
        cache[sym] = (agora, estrutura, brick)
        return estrutura, brick

    @staticmethod
    def _enviar_ordem_tendencia_mt5_sync(
        ativo: str,
        lado: str,
        volume: float,
        stop_preco: float,
    ) -> Dict[str, Any]:
        """Envia ordem a mercado para TENDENCIA_NOVA com magic proprio (20600000)."""
        if str(ativo or "").strip().upper() in ATIVOS_SEM_MT5:
            return {"ok": False, "erro": "ativo_sem_mt5"}
        try:
            import MetaTrader5 as mt5
        except ImportError:
            return {"ok": False, "erro": "MetaTrader5 indisponivel"}

        if mt5.terminal_info() is None or mt5.account_info() is None:
            mt5_path = ExecutorSimulado._resolver_terminal_mt5()
            ok_init = mt5.initialize(path=mt5_path) if mt5_path else mt5.initialize()
            if not ok_init:
                return {"ok": False, "erro": f"MT5 initialize falhou: {mt5.last_error()}"}

        try:
            conta = mt5.account_info()
            if conta is None:
                return {"ok": False, "erro": "Conta MT5 indisponivel"}
            if int(getattr(conta, "trade_mode", 2)) == 2:
                return {"ok": False, "erro": "BLOQUEADO: conta REAL"}
            conta_demo = os.getenv("EXECUTOR_CONTA_DEMO", "").strip()
            if conta_demo and str(conta.login) != conta_demo:
                return {"ok": False, "erro": f"BLOQUEADO: conta {conta.login} != DEMO {conta_demo}"}

            sym_up = str(ativo or "").strip().upper()
            info = mt5.symbol_info(sym_up)
            if info is None:
                return {"ok": False, "erro": f"Simbolo {sym_up} nao encontrado"}
            if not getattr(info, "visible", True):
                mt5.symbol_select(sym_up, True)
            tk = mt5.symbol_info_tick(sym_up)
            if tk is None:
                return {"ok": False, "erro": f"Sem cotacao para {sym_up}"}

            eh_compra = str(lado).upper() == "COMPRA"
            preco = float(tk.ask if eh_compra else tk.bid)
            digits = int(getattr(info, "digits", 5) or 5)
            passo = float(getattr(info, "trade_tick_size", 0.0) or getattr(info, "point", 0.0) or 0.0)
            vol = ExecutorSimulado._normalizar_volume_mt5(float(volume), info)
            sl_px = ExecutorSimulado._normalizar_preco_mt5(float(stop_preco), passo, digits) if stop_preco > 0 else 0.0

            ultimo_erro = "falha desconhecida"
            for fill in ExecutorSimulado._fillings_mt5(mt5, info):
                req = {
                    "action": mt5.TRADE_ACTION_DEAL,
                    "symbol": str(info.name),
                    "volume": vol,
                    "type": mt5.ORDER_TYPE_BUY if eh_compra else mt5.ORDER_TYPE_SELL,
                    "price": preco,
                    "sl": sl_px,
                    "tp": 0.0,
                    "deviation": 30,
                    "magic": MAGIC_TENDENCIA_NOVA,
                    "comment": "TendenciaNova",
                    "type_time": mt5.ORDER_TIME_GTC,
                    "type_filling": fill,
                }
                res = mt5.order_send(req)
                if res is not None and int(getattr(res, "retcode", -1)) in (
                    mt5.TRADE_RETCODE_DONE,
                    mt5.TRADE_RETCODE_DONE_PARTIAL,
                ):
                    ticket = int(getattr(res, "order", 0) or 0)
                    # Resolve position_id real no MT5 para parciais/SLTP por ticket
                    pos_list = [
                        p for p in (mt5.positions_get(symbol=str(info.name)) or [])
                        if int(getattr(p, "magic", 0) or 0) == MAGIC_TENDENCIA_NOVA
                    ]
                    if pos_list:
                        pos_list.sort(key=lambda p: int(getattr(p, "time_msc", getattr(p, "time", 0)) or 0), reverse=True)
                        ticket = int(getattr(pos_list[0], "ticket", ticket) or ticket)
                    return {"ok": True, "ticket": ticket, "preco": float(getattr(res, "price", preco) or preco), "lote": vol}
                if res is not None:
                    ultimo_erro = f"retcode={getattr(res, 'retcode', '?')} {getattr(res, 'comment', '')}"
            return {"ok": False, "erro": ultimo_erro}
        except Exception as exc:
            return {"ok": False, "erro": str(exc)}

    @staticmethod
    def _modificar_stop_ticket_mt5_sync(ativo: str, ticket: int, novo_stop: float) -> bool:
        """Atualiza o SL de um ticket especifico da TENDENCIA_NOVA no MT5."""
        if not ticket or int(ticket) <= 0 or novo_stop <= 0:
            return False
        try:
            import MetaTrader5 as mt5
        except ImportError:
            return False
        try:
            if mt5.terminal_info() is None or mt5.account_info() is None:
                return False
            conta = mt5.account_info()
            if conta is None or int(getattr(conta, "trade_mode", 2)) == 2:
                return False
            encontradas = mt5.positions_get(ticket=int(ticket)) or []
            if not encontradas:
                return False
            pos = encontradas[0]
            sym = str(pos.symbol)
            info = mt5.symbol_info(sym)
            digits = int(getattr(info, "digits", 5) or 5) if info else 5
            passo = float(getattr(info, "trade_tick_size", 0.0) or getattr(info, "point", 0.0) or 0.0) if info else 0.0
            sl_alvo = ExecutorSimulado._normalizar_preco_mt5(float(novo_stop), passo, digits)
            req = {
                "action": mt5.TRADE_ACTION_SLTP,
                "symbol": sym,
                "position": int(pos.ticket),
                "sl": float(sl_alvo),
                "tp": float(pos.tp or 0.0),
            }
            res = mt5.order_send(req)
            return bool(res and int(getattr(res, "retcode", 0)) in (10009, 10008))
        except Exception:
            return False

    @staticmethod
    def _fechar_ticket_mt5_sync(ativo: str, ticket: int, motivo: str = "TENDENCIA_NOVA") -> bool:
        """Fecha integralmente um ticket especifico da TENDENCIA_NOVA no MT5."""
        if not ticket or int(ticket) <= 0:
            return False
        try:
            import MetaTrader5 as mt5
        except ImportError:
            return False
        try:
            if mt5.terminal_info() is None or mt5.account_info() is None:
                return False
            conta = mt5.account_info()
            if conta is None or int(getattr(conta, "trade_mode", 2)) == 2:
                return False
            encontradas = mt5.positions_get(ticket=int(ticket)) or []
            if not encontradas:
                return False
            pos = encontradas[0]
            sym = str(pos.symbol)
            info = mt5.symbol_info(sym)
            tk = mt5.symbol_info_tick(sym)
            if tk is None:
                return False
            eh_compra = int(pos.type) == 0
            preco = float(tk.bid if eh_compra else tk.ask)
            for fill in ExecutorSimulado._fillings_mt5(mt5, info):
                req = {
                    "action": mt5.TRADE_ACTION_DEAL,
                    "position": int(pos.ticket),
                    "symbol": sym,
                    "volume": float(pos.volume),
                    "type": mt5.ORDER_TYPE_SELL if eh_compra else mt5.ORDER_TYPE_BUY,
                    "price": preco,
                    "deviation": 30,
                    "magic": int(getattr(pos, "magic", MAGIC_TENDENCIA_NOVA) or MAGIC_TENDENCIA_NOVA),
                    "comment": motivo[:31],
                    "type_time": mt5.ORDER_TIME_GTC,
                    "type_filling": fill,
                }
                res = mt5.order_send(req)
                if res is not None and int(getattr(res, "retcode", -1)) in (
                    mt5.TRADE_RETCODE_DONE,
                    mt5.TRADE_RETCODE_DONE_PARTIAL,
                ):
                    return True
            return False
        except Exception:
            return False

    @staticmethod
    def _registrar_tendencia_nova_arquivo(
        evento: str,
        pos: PosicaoSimulada,
        preco: float,
        motivo: str = "",
        resultado: str = "",
        pnl_bps: float = 0.0,
        pnl_fin: float = 0.0,
        lote_evento: Optional[float] = None,
        perna_id: str = "",
    ) -> None:
        """Persiste registros da TENDENCIA_NOVA separados por perfil (Forex vs B3)."""
        registro = {
            "ts": _agora().isoformat(),
            "data_brt": _data_hoje_brt(),
            "perfil": "B3" if _PERFIL_B3 else "FOREX",
            "evento": evento,
            "ativo": pos.ativo,
            "lado": pos.lado,
            "ticket": pos.ticket,
            "lote": float(lote_evento if lote_evento is not None else (pos.lote or 0.0)),
            "preco_entrada": round(float(pos.preco_entrada), 6),
            "preco_evento": round(float(preco), 6),
            "stop": round(float(pos.stop), 6),
            "parcial_feita": bool(pos.parcial_p1_feita),
            "motivo": motivo,
            "resultado": resultado,
            "pnl_bps": round(float(pnl_bps), 3),
            "pnl_fin": round(float(pnl_fin), 2),
            "perna_id": perna_id,
        }
        try:
            os.makedirs(os.path.dirname(os.path.abspath(ARQUIVO_TENDENCIA_NOVA_OPS)), exist_ok=True)
            with open(ARQUIVO_TENDENCIA_NOVA_OPS, "a", encoding="utf-8") as arq:
                arq.write(json.dumps(registro, ensure_ascii=False) + "\n")
        except Exception as exc:
            logger.warning("falha ao gravar registro TENDENCIA_NOVA: %s", exc)

        if evento != "FECHAMENTO":
            return
        try:
            os.makedirs(os.path.dirname(os.path.abspath(ARQUIVO_TENDENCIA_NOVA_RESUMO)), exist_ok=True)
            resumo: Dict[str, Any] = {}
            if os.path.isfile(ARQUIVO_TENDENCIA_NOVA_RESUMO):
                with open(ARQUIVO_TENDENCIA_NOVA_RESUMO, "r", encoding="utf-8") as arq:
                    bruto = json.load(arq)
                    if isinstance(bruto, dict):
                        resumo = bruto
            dia = registro["data_brt"]
            por_dia = resumo.setdefault("por_dia", {})
            st_dia = por_dia.setdefault(dia, {"trades": 0, "acertos": 0, "erros": 0, "pnl_fin": 0.0, "ativos": {}})
            st_dia["trades"] = int(st_dia.get("trades", 0)) + 1
            if resultado == "ACERTO":
                st_dia["acertos"] = int(st_dia.get("acertos", 0)) + 1
            elif resultado == "ERRO":
                st_dia["erros"] = int(st_dia.get("erros", 0)) + 1
            st_dia["pnl_fin"] = round(float(st_dia.get("pnl_fin", 0.0)) + float(pnl_fin), 2)
            st_dia["win_rate"] = round(st_dia["acertos"] / st_dia["trades"] * 100.0, 2) if st_dia["trades"] > 0 else 0.0
            st_at = st_dia["ativos"].setdefault(pos.ativo, {"trades": 0, "acertos": 0, "pnl_fin": 0.0})
            st_at["trades"] += 1
            if resultado == "ACERTO":
                st_at["acertos"] += 1
            st_at["pnl_fin"] = round(float(st_at["pnl_fin"]) + float(pnl_fin), 2)
            resumo["perfil"] = "B3" if _PERFIL_B3 else "FOREX"
            resumo["atualizado_em"] = registro["ts"]
            tmp = ARQUIVO_TENDENCIA_NOVA_RESUMO + ".tmp"
            with open(tmp, "w", encoding="utf-8") as arq:
                json.dump(resumo, arq, ensure_ascii=False, indent=2)
            os.replace(tmp, ARQUIVO_TENDENCIA_NOVA_RESUMO)
        except Exception as exc:
            logger.warning("falha ao atualizar resumo TENDENCIA_NOVA: %s", exc)

    async def _fechar_tendencia_nova(
        self,
        pos: PosicaoSimulada,
        preco: float,
        motivo: str,
    ) -> None:
        """Encerra a posicao TENDENCIA_NOVA, registra no historico e aplica cooldown."""
        self.abertas_tendencia.pop(pos.ativo, None)
        agora_mono = asyncio.get_running_loop().time()
        self._tendencia_cooldown_ate[pos.ativo] = agora_mono + TENDENCIA_NOVA_COOLDOWN_S

        if ENVIAR_MT5 and pos.ticket and int(pos.ticket) > 0:
            await asyncio.to_thread(self._fechar_ticket_mt5_sync, pos.ativo, int(pos.ticket), motivo)

        pnl_bps = pos.pnl_bps(_com_slippage(pos.lado, preco))
        resultado = "ACERTO" if pnl_bps > 0 else ("ERRO" if pnl_bps < 0 else "EXPIRADO")
        lote_ef = pos.lote or await self._lote_para_ativo(pos.ativo)
        pnl_usd = self._pnl_usd(pos, preco, lote=lote_ef)
        self._registrar_tendencia_nova_arquivo(
            "FECHAMENTO", pos, preco, motivo=motivo, resultado=resultado,
            pnl_bps=pnl_bps, pnl_fin=pnl_usd, lote_evento=lote_ef,
        )
        logger.info(
            "TENDENCIA_NOVA FECHADA ativo=%s lado=%s motivo=%s resultado=%s entrada=%.5f saida=%.5f pnl=%.2fbps (%.2f)",
            pos.ativo, pos.lado, motivo, resultado, pos.preco_entrada, preco, pnl_bps, pnl_usd,
        )
        await self._salvar_tendencia_nova()

    async def _processar_tendencia_nova(self, ativo: str, payload: Dict[str, Any]) -> None:
        """Estrategia dedicada TENDENCIA_NOVA: entra no inicio da perna e conduz ate reversao."""
        if not TENDENCIA_NOVA_ATIVA:
            return
        if TENDENCIA_NOVA_ATIVOS and ativo not in TENDENCIA_NOVA_ATIVOS:
            return

        px_ref = float(payload.get("last") or payload.get("bid") or 0.0)
        if px_ref <= 0:
            return

        estrutura, brick = await self._estrutura_tendencia_nova(ativo, px_ref)
        agora_mono = asyncio.get_running_loop().time()
        ex_payload = payload.get("exaustao")
        if isinstance(ex_payload, dict) and ex_payload.get("lado"):
            self._exaustao_recente[ativo] = (agora_mono, ex_payload)
        ex_item = self._exaustao_recente.get(ativo)
        ex_ativa = ex_item[1] if (ex_item and (agora_mono - ex_item[0]) <= 60.0) else None
        rev_ex = (
            confirmar_reversao_por_exaustao(ex_ativa, px_ref, brick, TENDENCIA_NOVA_EXAUSTAO_BRICKS)
            if TENDENCIA_NOVA_EXAUSTAO else None
        )

        dir_macro = str(estrutura.get("direcao") or "NEUTRO").upper()
        dir_anterior = self._tendencia_ultima_dir.get(ativo, "NEUTRO")
        self._tendencia_ultima_dir[ativo] = dir_macro

        pos = self.abertas_tendencia.get(ativo)
        if pos is not None:
            preco_saida = _preco_de_saida(payload, pos.lado) or px_ref
            pos.preco_ultimo = preco_saida
            if pos.lado == "COMPRA":
                pos.melhor_preco = max(pos.melhor_preco or preco_saida, preco_saida)
                pos.pior_preco = min(pos.pior_preco or preco_saida, preco_saida)
            else:
                pos.melhor_preco = min(pos.melhor_preco or preco_saida, preco_saida)
                pos.pior_preco = max(pos.pior_preco or preco_saida, preco_saida)

            # 1) Reversao da perna maior ou exaustao confirmada: encerra imediatamente
            if (pos.lado == "COMPRA" and dir_macro == "BAIXA") or (pos.lado == "VENDA" and dir_macro == "ALTA"):
                await self._fechar_tendencia_nova(pos, preco_saida, "REVERSAO_MACRO")
                return
            if rev_ex and (
                (pos.lado == "COMPRA" and rev_ex["direcao"] == "BAIXA")
                or (pos.lado == "VENDA" and rev_ex["direcao"] == "ALTA")
            ):
                await self._fechar_tendencia_nova(pos, preco_saida, "EXAUSTAO_REVERSAO")
                return

            # 2) Stop estrutural atingido
            stop_atingido = (
                (pos.lado == "COMPRA" and preco_saida <= pos.stop)
                or (pos.lado == "VENDA" and preco_saida >= pos.stop)
            )
            if stop_atingido:
                await self._fechar_tendencia_nova(pos, pos.stop, "stop_estrutural")
                return

            alterou = False
            sinal = 1.0 if pos.lado == "COMPRA" else -1.0
            ganho_pts = (preco_saida - pos.preco_entrada) * sinal

            # 2b) Se surgir exaustao contraria ainda sem confirmar 2 bricks, aperta o stop para 1.5 bricks
            if TENDENCIA_NOVA_EXAUSTAO and isinstance(ex_ativa, dict):
                lado_ex = str(ex_ativa.get("lado") or "").upper()
                if (pos.lado == "COMPRA" and lado_ex == "VENDA") or (pos.lado == "VENDA" and lado_ex == "COMPRA"):
                    stop_ap = _arredondar_tick_b3(ativo, preco_saida - sinal * 1.5 * brick)
                    if (pos.lado == "COMPRA" and stop_ap > pos.stop) or (pos.lado == "VENDA" and stop_ap < pos.stop):
                        pos.stop = stop_ap
                        pos.trailing_ativo = True
                        pos.motivo_protecao = "aperto_exaustao"
                        if ENVIAR_MT5 and pos.ticket and int(pos.ticket) > 0:
                            await asyncio.to_thread(
                                self._modificar_stop_ticket_mt5_sync, ativo, int(pos.ticket), pos.stop
                            )
                        alterou = True

            # 3) Parcial leve + Break-Even
            if (
                TENDENCIA_NOVA_PARCIAL_FRACAO > 0.0
                and not pos.parcial_p1_feita
                and ganho_pts >= TENDENCIA_NOVA_PARCIAL_BRICKS * brick
            ):
                lote_atual = float(pos.lote or await self._lote_para_ativo(ativo))
                vol_parcial = round(lote_atual * TENDENCIA_NOVA_PARCIAL_FRACAO, 6)
                executou_parcial = True
                if ENVIAR_MT5 and pos.ticket and int(pos.ticket) > 0:
                    res_p = await asyncio.to_thread(
                        self._fechar_parcial_mt5_sync,
                        ativo,
                        pos.lado,
                        vol_parcial,
                        int(pos.ticket),
                        "tendencia_parcial",
                    )
                    executou_parcial = bool(res_p.get("ok"))
                    if executou_parcial:
                        fechado = float(res_p.get("volume_fechado") or vol_parcial)
                        pos.lote = max(0.0, round(lote_atual - fechado, 6))
                if executou_parcial:
                    pos.parcial_p1_feita = True
                    pos.parcial_p1_preco = preco_saida
                    be_stop = _arredondar_tick_b3(ativo, pos.preco_entrada + sinal * 0.2 * brick)
                    if (pos.lado == "COMPRA" and be_stop > pos.stop) or (pos.lado == "VENDA" and be_stop < pos.stop):
                        pos.stop = be_stop
                        pos.breakeven_ativo = True
                        if ENVIAR_MT5 and pos.ticket and int(pos.ticket) > 0:
                            await asyncio.to_thread(
                                self._modificar_stop_ticket_mt5_sync, ativo, int(pos.ticket), pos.stop
                            )
                    self._registrar_tendencia_nova_arquivo(
                        "PARCIAL", pos, preco_saida, motivo="tendencia_parcial", lote_evento=vol_parcial,
                    )
                    alterou = True

            # 4) Trailing estrutural por pivos ZigZag
            novo_stop = atualizar_trailing_estrutural(
                pos.lado,
                pos.stop,
                preco_saida,
                brick,
                estrutura,
                margem_bricks=TENDENCIA_NOVA_MARGEM_STOP_BRICKS,
            )
            if novo_stop is not None:
                novo_stop = _arredondar_tick_b3(ativo, novo_stop)
                if (pos.lado == "COMPRA" and novo_stop > pos.stop) or (pos.lado == "VENDA" and novo_stop < pos.stop):
                    pos.stop = novo_stop
                    pos.trailing_ativo = True
                    pos.motivo_protecao = "trailing_estrutural"
                    if ENVIAR_MT5 and pos.ticket and int(pos.ticket) > 0:
                        await asyncio.to_thread(
                            self._modificar_stop_ticket_mt5_sync, ativo, int(pos.ticket), pos.stop
                        )
                    alterou = True

            if alterou:
                await self._salvar_tendencia_nova()
            return

        # Sem posicao aberta: verifica condicoes de entrada (ZigZag ou exaustao + 2 bricks)
        origem_exaustao = False
        if rev_ex and rev_ex["direcao"] in ("ALTA", "BAIXA"):
            dir_entrada = str(rev_ex["direcao"])
            perna_id = f"EX:{dir_entrada}:{round(float(rev_ex['ancora']), 6)}"
            origem_exaustao = True
        elif dir_macro in ("ALTA", "BAIXA"):
            dir_entrada = dir_macro
            perna_id = identificador_perna(dir_macro, estrutura)
        else:
            return

        if self.bloqueado or ativo in self.pausados or ativo in self._autocal_pausados_extremo:
            return
        if not payload.get("pode_operar"):
            return
        if self._fora_janela_b3_entrada(ativo):
            return

        if agora_mono < self._tendencia_cooldown_ate.get(ativo, 0.0):
            return

        mudou_direcao = dir_anterior != dir_entrada
        nova_perna = perna_id != self._tendencia_ultima_perna.get(ativo)
        if not (origem_exaustao and nova_perna) and not (mudou_direcao or nova_perna):
            return

        lado = "COMPRA" if dir_entrada == "ALTA" else "VENDA"
        if not origem_exaustao and self._macd_contrario(lado, payload):
            return
        bid = float(payload.get("bid") or 0.0)
        ask = float(payload.get("ask") or 0.0)
        preco_entrada = (ask or px_ref) if lado == "COMPRA" else (bid or px_ref)
        if preco_entrada <= 0:
            return

        stop_inicial = _arredondar_tick_b3(
            ativo,
            calcular_stop_estrutural(
                lado,
                preco_entrada,
                brick,
                estrutura,
                margem_bricks=TENDENCIA_NOVA_MARGEM_STOP_BRICKS,
            ),
        )
        lote_ordem = TENDENCIA_NOVA_LOTE if TENDENCIA_NOVA_LOTE > 0.0 else await self._lote_para_ativo(ativo)

        ticket_mt5: Optional[int] = None
        if ENVIAR_MT5 and self._conta_giro_ok():
            res_mt5 = await asyncio.to_thread(
                self._enviar_ordem_tendencia_mt5_sync, ativo, lado, lote_ordem, stop_inicial
            )
            if not res_mt5.get("ok"):
                if self._deve_logar(ativo, "tendencia_nova_erro_mt5"):
                    logger.warning(
                        "TENDENCIA_NOVA MT5 falhou ativo=%s lado=%s: %s",
                        ativo, lado, res_mt5.get("erro"),
                    )
                return
            ticket_mt5 = int(res_mt5.get("ticket") or 0) or None
            preco_entrada = float(res_mt5.get("preco") or preco_entrada)
            lote_ordem = float(res_mt5.get("lote") or lote_ordem)

        self._tendencia_ultima_perna[ativo] = perna_id
        self.abertas_tendencia[ativo] = PosicaoSimulada(
            ativo=ativo,
            lado=lado,
            preco_entrada=preco_entrada,
            stop=stop_inicial,
            alvo=0.0,
            aberto_em=_agora().isoformat(),
            aberto_monotonic=agora_mono,
            delta=float(payload.get("delta") or 0.0),
            imbalance=float(payload.get("imbalance") or 0.0),
            regime=payload.get("regime"),
            preco_ultimo=preco_entrada,
            melhor_preco=preco_entrada,
            pior_preco=preco_entrada,
            origem="TENDENCIA_NOVA",
            lote=lote_ordem,
            ticket=ticket_mt5,
            lote_inicial=lote_ordem,
        )
        await self._salvar_tendencia_nova()
        self._registrar_tendencia_nova_arquivo(
            "ABERTURA", self.abertas_tendencia[ativo], preco_entrada,
            motivo=str(estrutura.get("motivo") or "inicio_perna"),
            lote_evento=lote_ordem, perna_id=perna_id,
        )
        logger.info(
            "TENDENCIA_NOVA ABERTA ativo=%s lado=%s perna=%s entrada=%.5f stop_estrutural=%.5f lote=%.2f ticket=%s",
            ativo, lado, perna_id, preco_entrada, stop_inicial, lote_ordem, ticket_mt5 or "-",
        )

    async def _tendencia_macro_permite(self, ativo: str, lado: str, preco_atual: float = 0.0) -> Tuple[bool, Dict[str, Any]]:
        """Verifica com cache de 5s se a perna maior (ZigZag) permite o lado desejado."""
        sym = str(ativo or "").strip().upper()
        cache = getattr(self, "_tendencia_macro_cache", None)
        if cache is None:
            cache = {}
            self._tendencia_macro_cache = cache
        agora = asyncio.get_running_loop().time()
        item = cache.get(sym)
        if item and (agora - item[0]) < 5.0:
            info = item[1]
        else:
            velas: List[Any] = []
            try:
                bruto = await self.redis.get(f"b3:historico:velas1m:{sym}")
                if bruto:
                    dec = json.loads(bruto)
                    if isinstance(dec, list):
                        velas = dec
            except Exception:
                pass
            brick = float((self.giro._spec_hedge_b3(sym, preco_atual) or {}).get("brick") or 1.0)
            info = calcular_tendencia_perna_maior(velas, brick, PERNA_MAIOR_BRICKS, preco_atual)
            cache[sym] = (agora, info)
        return tendencia_permite_lado(str(info.get("direcao") or "NEUTRO"), lado), info

    async def _aplicar_giro_lab(self) -> None:
        """Le b3:config:giro_lab com cache de 2 s e aplica max_lado, espaco e stop_emerg por ativo."""
        agora = asyncio.get_running_loop().time()
        if agora - getattr(self, "_giro_lab_ts", 0.0) < 2.0:
            return
        self._giro_lab_ts = agora
        try:
            bruto = await self.redis.hgetall(CHAVE_CONFIG_GIRO_LAB)
        except Exception:
            return
        for chave, valor in (bruto or {}).items():
            if isinstance(valor, (bytes, bytearray)):
                try:
                    valor = valor.decode("utf-8")
                except Exception:
                    continue
            if not isinstance(valor, str):
                continue
            try:
                dec = json.loads(valor)
            except json.JSONDecodeError:
                continue
            if not isinstance(dec, dict):
                continue
            sym = str(chave).strip().upper()
            if not sym:
                continue
            ml = int(dec.get("max_lado") or 0)
            esp = float(dec.get("espaco_bricks") or 0.0)
            stop_em = float(dec.get("stop_emerg_usd") or 0.0)
            if ml >= 1:
                self.giro.hedge_max_lado_por_ativo[sym] = ml
            if esp >= 1.0:
                self.giro.hedge_espaco_por_ativo[sym] = esp
            if stop_em > 0.0:
                self.giro.hedge_stop_emerg_por_ativo[sym] = stop_em

    async def _ler_seguranca_usd(self) -> Dict[str, Any]:
        """Le b3:config:seguranca com cache de 1 s (hash ativo -> JSON)."""
        agora = asyncio.get_running_loop().time()
        if agora - self._seguranca_ts < 1.0:
            return self._seguranca_cache
        self._seguranca_ts = agora
        try:
            bruto = await self.redis.hgetall(CHAVE_CONFIG_SEGURANCA)
        except Exception:
            return self._seguranca_cache
        dados: Dict[str, Any] = {}
        for chave, valor in (bruto or {}).items():
            if isinstance(valor, (bytes, bytearray)):
                try:
                    valor = valor.decode("utf-8")
                except Exception:
                    continue
            dec = valor
            if isinstance(valor, str):
                try:
                    dec = json.loads(valor)
                except json.JSONDecodeError:
                    continue
            if isinstance(dec, dict):
                dados[str(chave).strip().upper()] = dec
        self._seguranca_cache = dados
        return dados

    def _seguranca_usd_do_ativo(self, seg_map: Any, ativo: str) -> Dict[str, float]:
        """Resolve os parametros USD/BRL do ativo (camada efetiva AUTO se ativa, senao base)."""
        sym = (ativo or "").strip().upper()
        item = None
        if isinstance(seg_map, dict):
            item = seg_map.get(sym)
            if item is None:
                item = next((v for k, v in seg_map.items() if str(k).strip().upper() == sym), None)
        base = normalizar_parametros(item, ativo=sym)
        ov = self._autocal_seg_override.get(sym)
        if isinstance(ov, dict) and ov:
            return normalizar_parametros({**base, **ov}, ativo=sym)
        return base

    def _preco_para_lucro_usd(self, posicao: PosicaoSimulada, alvo_usd: float, lote: float) -> Optional[float]:
        """Converte um lucro desejado em USD para o preco de stop correspondente."""
        sinal = 1.0 if posicao.lado == "COMPRA" else -1.0
        entrada = float(posicao.preco_entrada or 0.0)
        if entrada <= 0 or alvo_usd <= 0:
            return None
        preco_teste = entrada * (1.0 + sinal * 0.01)
        pnl_teste = self._pnl_usd(posicao, preco_teste, lote=lote)
        delta_teste = abs(preco_teste - entrada)
        if delta_teste <= 0 or pnl_teste <= 0:
            return None
        delta = alvo_usd * delta_teste / pnl_teste
        return entrada + sinal * delta

    def _atualizar_seguranca_usd(
        self, posicao: PosicaoSimulada, seg: Dict[str, float], lote: float
    ) -> bool:
        """Break-even e trailing stop em USD por ativo (vale tambem para MACD_ZERO)."""
        if posicao.melhor_preco is None:
            return False
        sinal = 1.0 if posicao.lado == "COMPRA" else -1.0
        entrada = float(posicao.preco_entrada or 0.0)
        if entrada <= 0:
            return False
        lote_ef = float(posicao.lote_inicial or lote or posicao.lote or 0.0)
        if lote_ef <= 0:
            return False
        pnl_pico = self._pnl_usd(posicao, posicao.melhor_preco, lote=lote_ef)
        pnl_1bp = abs(self._pnl_usd(posicao, entrada + sinal * _bps(entrada, 1.0), lote=lote_ef))
        custo_saida = pnl_1bp * max(0.0, SLIPPAGE_BPS)
        piso_atual = max(0.0, self._pnl_usd(posicao, posicao.stop, lote=lote_ef)) if posicao.stop > 0 else 0.0
        calc = calcular_seguranca_usd(pnl_pico, pnl_pico, piso_atual, seg, custo_saida)
        if calc["piso_usd"] <= piso_atual + 1e-9:
            return False
        novo_stop = self._preco_para_lucro_usd(posicao, calc["piso_usd"], lote_ef)
        if novo_stop is None or novo_stop <= 0:
            return False
        novo_stop = round(novo_stop, 6)
        if (novo_stop - posicao.stop) * sinal <= 1e-9:
            return False
        posicao.stop = novo_stop
        posicao.trailing_ativo = True
        if calc.get("motivo") == "breakeven":
            posicao.breakeven_ativo = True
            posicao.motivo_protecao = "breakeven"
        else:
            posicao.motivo_protecao = "trailing"
        logger.info(
            "SEGURANCA USD %s ativo=%s %s pico=%.2f piso=%.2f motivo=%s entrada=%.5f -> stop=%.5f",
            calc.get("motivo") or "trailing", posicao.ativo, posicao.lado,
            pnl_pico, calc["piso_usd"], posicao.motivo_protecao, entrada, posicao.stop,
        )
        return True

    @staticmethod
    def _calcular_parcial_volume(
        lote_inicial: float,
        lote_atual: float,
        fracao: float,
        step: float = 0.01,
        min_lote: float = 0.01,
    ) -> float:
        """Calcula volume da saida parcial respeitando step e mantendo lote minimo aberto."""
        if lote_inicial <= 0 or lote_atual <= 0 or fracao <= 0 or step <= 0 or min_lote <= 0:
            return 0.0
        # Garante que ha margem acima do minimo para dividir a posicao
        if lote_atual < (min_lote * 2.0 - 1e-9):
            return 0.0
        alvo = lote_inicial * fracao
        passos = int(round(alvo / step))
        vol = round(passos * step, 6)
        if vol < min_lote:
            vol = round(min_lote, 6)
        max_fechavel = round(lote_atual - min_lote, 6)
        if max_fechavel < min_lote - 1e-9:
            return 0.0
        if vol > max_fechavel:
            passos_max = int((max_fechavel + 1e-9) / step)
            vol = round(passos_max * step, 6)
        if vol < min_lote - 1e-9 or (lote_atual - vol) < min_lote - 1e-9:
            return 0.0
        return vol

    @staticmethod
    def _passo_e_min_lote(ativo: str) -> Tuple[float, float]:
        sym = str(ativo or "").strip().upper()
        if sym.startswith(("WIN", "WDO", "IND", "DOL")):
            return 1.0, 1.0
        return 0.01, 0.01

    @staticmethod
    @_com_lock_mt5
    def _fechar_parcial_mt5_sync(
        ativo: str,
        lado: str,
        volume: float,
        ticket: Optional[int] = None,
        motivo: str = "parcial",
    ) -> Dict[str, Any]:
        """Fecha parcialmente uma posicao no MT5 pelo ticket ou ativo/lado (100% conta DEMO)."""
        if volume <= 0:
            return {"ok": False, "erro": "Volume invalido"}
        try:
            import MetaTrader5 as mt5
        except ImportError:
            return {"ok": False, "erro": "Biblioteca MetaTrader5 indisponivel"}

        if mt5.terminal_info() is None or mt5.account_info() is None:
            mt5_path = ExecutorSimulado._resolver_terminal_mt5()
            ok_init = mt5.initialize(path=mt5_path) if mt5_path else mt5.initialize()
            if not ok_init:
                return {"ok": False, "erro": f"MT5 initialize falhou: {mt5.last_error()}"}

        try:
            conta = mt5.account_info()
            if conta is None:
                return {"ok": False, "erro": "Conta MT5 indisponivel"}
            if int(getattr(conta, "trade_mode", 2)) == 2:
                return {"ok": False, "erro": "BLOQUEADO: conta REAL"}
            conta_demo = os.getenv("EXECUTOR_CONTA_DEMO", "").strip()
            if conta_demo and str(conta.login) != conta_demo:
                return {"ok": False, "erro": f"BLOQUEADO: conta {conta.login} != DEMO {conta_demo}"}

            pos = None
            if ticket and int(ticket) > 0:
                encontradas = mt5.positions_get(ticket=int(ticket)) or []
                if encontradas:
                    pos = encontradas[0]
            if pos is None:
                todas = mt5.positions_get(symbol=ativo) or []
                tipo_esp = 0 if lado == "COMPRA" else 1
                cands = [p for p in todas if int(getattr(p, "type", -1)) == tipo_esp]
                if cands:
                    cands.sort(key=lambda p: float(getattr(p, "volume", 0.0)), reverse=True)
                    pos = cands[0]
            if pos is None:
                return {"ok": False, "erro": f"Posicao {ativo} {lado} nao encontrada"}

            sym = str(pos.symbol)
            info = mt5.symbol_info(sym)
            tk = mt5.symbol_info_tick(sym)
            if tk is None:
                return {"ok": False, "erro": f"Sem cotacao para {sym}"}

            vol_pos = float(getattr(pos, "volume", 0.0) or 0.0)
            step = float(getattr(info, "volume_step", 0.01) or 0.01) if info else 0.01
            vol_min = float(getattr(info, "volume_min", 0.01) or 0.01) if info else 0.01
            vol_req = ExecutorSimulado._calcular_parcial_volume(volume, vol_pos, 1.0, step=step, min_lote=vol_min)
            if vol_req <= 0:
                return {"ok": False, "erro": f"Volume {vol_pos} indivisivel para parcial {volume}"}

            eh_compra = int(pos.type) == 0
            tipo_fech = mt5.ORDER_TYPE_SELL if eh_compra else mt5.ORDER_TYPE_BUY
            preco = float(tk.bid if eh_compra else tk.ask)
            fill_mask = int(getattr(info, "filling_mode", 0) or 0) if info else 0
            fillings = []
            if (fill_mask & 2) != 0:
                fillings.append(mt5.ORDER_FILLING_IOC)
            if (fill_mask & 1) != 0:
                fillings.append(mt5.ORDER_FILLING_FOK)
            fillings.append(mt5.ORDER_FILLING_RETURN)
            fillings = list(dict.fromkeys(fillings + [mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_FOK]))

            ultimo_erro = "falha desconhecida"
            for fill in fillings:
                req = {
                    "action": mt5.TRADE_ACTION_DEAL,
                    "position": int(pos.ticket),
                    "symbol": sym,
                    "volume": float(vol_req),
                    "type": tipo_fech,
                    "price": preco,
                    "deviation": 30,
                    "magic": int(getattr(pos, "magic", 0) or 0),
                    "comment": motivo[:31],
                    "type_time": mt5.ORDER_TIME_GTC,
                    "type_filling": fill,
                }
                res = mt5.order_send(req)
                if res is not None and int(getattr(res, "retcode", -1)) in (
                    mt5.TRADE_RETCODE_DONE,
                    mt5.TRADE_RETCODE_DONE_PARTIAL,
                ):
                    logger.info(
                        "PARCIAL MT5 %s ativo=%s %s ticket=#%d fechou=%.2f restante=%.2f @ %.5f",
                        motivo, sym, lado, int(pos.ticket), vol_req, round(vol_pos - vol_req, 6), preco,
                    )
                    return {"ok": True, "volume_fechado": vol_req, "preco": preco, "ticket": int(pos.ticket)}
                if res is not None:
                    ultimo_erro = f"retcode={getattr(res, 'retcode', '?')} {getattr(res, 'comment', '')}"
            return {"ok": False, "erro": ultimo_erro}
        except Exception as exc:
            return {"ok": False, "erro": str(exc)}

    async def _processar_parciais(self, posicao: PosicaoSimulada, preco: float) -> bool:
        """Executa saidas parciais automaticas 2/1/1 (50% na P1, 25% na P2, 25% trailing)."""
        if not PARCIAIS_ATIVO:
            return False
        lote_atual = float(posicao.lote or await self._lote_para_ativo(posicao.ativo) or 0.0)
        if lote_atual <= 0:
            return False
        if float(posicao.lote_inicial or 0.0) <= 0.0:
            posicao.lote_inicial = lote_atual
        lote_ref = float(posicao.lote_inicial)
        step, min_lote = self._passo_e_min_lote(posicao.ativo)
        if lote_atual < (min_lote * 2.0 - 1e-9):
            return False

        seg_map = await self._ler_seguranca_usd()
        seg = self._seguranca_usd_do_ativo(seg_map, posicao.ativo)
        be_usd = float(seg.get("break_even_usd") or 0.0)
        ts_gatilho = float(seg.get("trailing_gatilho_usd") or 0.0)
        precos_atualizados = False
        if not posicao.parcial_p1_feita and be_usd > 0:
            px_p1 = self._preco_para_lucro_usd(posicao, be_usd, lote_ref)
            if px_p1 and px_p1 > 0 and abs(float(posicao.parcial_p1_preco or 0.0) - px_p1) > 1e-8:
                posicao.parcial_p1_preco = round(float(px_p1), 6)
                precos_atualizados = True
        if not posicao.parcial_p2_feita and ts_gatilho > 0:
            px_p2 = self._preco_para_lucro_usd(posicao, ts_gatilho, lote_ref)
            if px_p2 and px_p2 > 0 and abs(float(posicao.parcial_p2_preco or 0.0) - px_p2) > 1e-8:
                posicao.parcial_p2_preco = round(float(px_p2), 6)
                precos_atualizados = True
        pnl_ref = self._pnl_usd(posicao, preco, lote=lote_ref)

        # P1: 50% ao atingir o gatilho de break-even em USD
        if not posicao.parcial_p1_feita and be_usd > 0 and pnl_ref >= be_usd:
            vol_p1 = self._calcular_parcial_volume(lote_ref, lote_atual, PARCIAL_P1_FRACAO, step=step, min_lote=min_lote)
            if vol_p1 > 0:
                if ENVIAR_MT5:
                    res = await asyncio.to_thread(
                        self._fechar_parcial_mt5_sync,
                        posicao.ativo,
                        posicao.lado,
                        vol_p1,
                        posicao.ticket,
                        "parcial_p1",
                    )
                    if not res.get("ok"):
                        logger.warning("PARCIAL P1 MT5 falhou ativo=%s: %s", posicao.ativo, res.get("erro"))
                        return False
                    vol_p1 = float(res.get("volume_fechado") or vol_p1)
                posicao.lote = round(max(min_lote, lote_atual - vol_p1), 6)
                posicao.parcial_p1_feita = True
                logger.info(
                    "PARCIAL P1 ativo=%s %s fechou=%.2f restante=%.2f pnl_ref=%.2f (gatilho=%.2f)",
                    posicao.ativo, posicao.lado, vol_p1, posicao.lote, pnl_ref, be_usd,
                )
                return True

        # P2: 25% ao atingir o gatilho de trailing em USD
        if posicao.parcial_p1_feita and not posicao.parcial_p2_feita and ts_gatilho > 0 and pnl_ref >= ts_gatilho:
            vol_p2 = self._calcular_parcial_volume(lote_ref, lote_atual, PARCIAL_P2_FRACAO, step=step, min_lote=min_lote)
            if vol_p2 > 0:
                if ENVIAR_MT5:
                    res = await asyncio.to_thread(
                        self._fechar_parcial_mt5_sync,
                        posicao.ativo,
                        posicao.lado,
                        vol_p2,
                        posicao.ticket,
                        "parcial_p2",
                    )
                    if not res.get("ok"):
                        logger.warning("PARCIAL P2 MT5 falhou ativo=%s: %s", posicao.ativo, res.get("erro"))
                        return False
                    vol_p2 = float(res.get("volume_fechado") or vol_p2)
                posicao.lote = round(max(min_lote, lote_atual - vol_p2), 6)
                posicao.parcial_p2_feita = True
                logger.info(
                    "PARCIAL P2 ativo=%s %s fechou=%.2f restante=%.2f pnl_ref=%.2f (gatilho=%.2f)",
                    posicao.ativo, posicao.lado, vol_p2, posicao.lote, pnl_ref, ts_gatilho,
                )
                return True

        return precos_atualizados

    async def _salvar_parciais_manuais(self) -> None:
        try:
            if self._parciais_manuais:
                payload = {str(k): v for k, v in self._parciais_manuais.items()}
                await self.redis.set(CHAVE_PARCIAIS_MANUAIS, json.dumps(payload))
            else:
                await self.redis.delete(CHAVE_PARCIAIS_MANUAIS)
        except Exception as exc:
            logger.warning("nao consegui salvar %s: %s", CHAVE_PARCIAIS_MANUAIS, exc)

    @staticmethod
    @_com_lock_mt5
    def _mover_stop_ticket_mt5_sync(ticket: int, novo_stop: float) -> bool:
        """Move o SL fisico de um ticket especifico no MT5 (100% conta DEMO)."""
        if not ENVIAR_MT5 or ticket <= 0 or novo_stop <= 0:
            return False
        try:
            import MetaTrader5 as mt5
        except ImportError:
            return False
        if mt5.terminal_info() is None or mt5.account_info() is None:
            mt5_path = ExecutorSimulado._resolver_terminal_mt5()
            ok_init = mt5.initialize(path=mt5_path) if mt5_path else mt5.initialize()
            if not ok_init:
                return False
        try:
            conta = mt5.account_info()
            if conta is None or int(getattr(conta, "trade_mode", 2)) == 2:
                return False
            conta_demo = os.getenv("EXECUTOR_CONTA_DEMO", "").strip()
            if conta_demo and str(conta.login) != conta_demo:
                return False
            posicoes = mt5.positions_get(ticket=int(ticket)) or []
            if not posicoes:
                return False
            p = posicoes[0]
            sym = str(p.symbol)
            eh_compra = int(p.type) == 0
            sl_atual = float(getattr(p, "sl", 0.0) or 0.0)
            info = mt5.symbol_info(sym)
            digitos = int(getattr(info, "digits", 5) or 5) if info else 5
            sl_fmt = round(float(novo_stop), digitos)
            if sl_atual > 0 and ((eh_compra and sl_fmt <= sl_atual) or (not eh_compra and sl_fmt >= sl_atual)):
                return False
            req = {
                "action": mt5.TRADE_ACTION_SLTP,
                "position": int(p.ticket),
                "symbol": sym,
                "sl": sl_fmt,
                "tp": float(getattr(p, "tp", 0.0) or 0.0),
            }
            res = mt5.order_send(req)
            ok = res is not None and int(getattr(res, "retcode", -1)) in (
                mt5.TRADE_RETCODE_DONE,
                mt5.TRADE_RETCODE_NO_CHANGES,
            )
            if ok:
                logger.info("BE/TS MANUAL MT5 ticket=#%d %s -> sl=%.5f", int(p.ticket), sym, sl_fmt)
            return ok
        except Exception:
            return False

    async def _executar_parcial_manual_ticket(
        self,
        ticket: int,
        st: Dict[str, Any],
        pos_tmp: PosicaoSimulada,
        pnl_ref: float,
        be_usd: float,
        ts_gatilho: float,
        step: float,
        min_lote: float,
        fonte: str = "",
        lote_mt5: Optional[float] = None,
    ) -> bool:
        """Executa P1/P2 de forma serializada por ticket para evitar disparo duplicado."""
        lock = self._parciais_manuais_locks.setdefault(ticket, asyncio.Lock())
        tag = f" ({fonte})" if fonte else ""
        async with lock:
            if ticket not in self._parciais_manuais:
                return False
            ativo = pos_tmp.ativo
            lado = pos_tmp.lado
            lote_ini = float(st.get("lote_inicial") or 0.0)
            lote_atual = float(st.get("lote_atual") or 0.0)
            if lote_mt5 is not None and lote_mt5 > 0 and lote_mt5 < lote_atual:
                lote_atual = lote_mt5
                st["lote_atual"] = lote_atual
            if lote_ini <= 0 or lote_atual < (min_lote * 2.0 - 1e-9):
                return False

            # P1 (50%) + BE positivo
            if not st.get("parcial_p1_feita") and be_usd > 0 and pnl_ref >= be_usd:
                vol_p1 = self._calcular_parcial_volume(
                    lote_ini, lote_atual, PARCIAL_P1_FRACAO, step=step, min_lote=min_lote
                )
                if vol_p1 > 0:
                    if ENVIAR_MT5:
                        res = await asyncio.to_thread(
                            self._fechar_parcial_mt5_sync, ativo, lado, vol_p1, ticket, "parcial_p1"
                        )
                        if not res.get("ok"):
                            logger.warning("PARCIAL P1 MANUAL%s falhou #%d %s: %s", tag, ticket, ativo, res.get("erro"))
                            return False
                        vol_p1 = float(res.get("volume_fechado") or vol_p1)
                    st["lote_atual"] = round(max(min_lote, lote_atual - vol_p1), 6)
                    st["parcial_p1_feita"] = True
                    logger.info(
                        "PARCIAL P1 MANUAL%s #%d %s %s fechou=%.2f restante=%.2f pnl_ref=%.2f",
                        tag, ticket, ativo, lado, vol_p1, st["lote_atual"], pnl_ref,
                    )
                    if ENVIAR_MT5:
                        piso_be = round(max(0.05, be_usd * 0.15), 2)
                        sl_be = self._preco_para_lucro_usd(pos_tmp, piso_be, lote_ini)
                        if sl_be and sl_be > 0:
                            asyncio.create_task(asyncio.to_thread(self._mover_stop_ticket_mt5_sync, ticket, sl_be))
                    return True

            # P2 (25%)
            if st.get("parcial_p1_feita") and not st.get("parcial_p2_feita") and ts_gatilho > 0 and pnl_ref >= ts_gatilho:
                vol_p2 = self._calcular_parcial_volume(
                    lote_ini, lote_atual, PARCIAL_P2_FRACAO, step=step, min_lote=min_lote
                )
                if vol_p2 > 0:
                    if ENVIAR_MT5:
                        res = await asyncio.to_thread(
                            self._fechar_parcial_mt5_sync, ativo, lado, vol_p2, ticket, "parcial_p2"
                        )
                        if not res.get("ok"):
                            logger.warning("PARCIAL P2 MANUAL%s falhou #%d %s: %s", tag, ticket, ativo, res.get("erro"))
                            return False
                        vol_p2 = float(res.get("volume_fechado") or vol_p2)
                    st["lote_atual"] = round(max(min_lote, lote_atual - vol_p2), 6)
                    st["parcial_p2_feita"] = True
                    logger.info(
                        "PARCIAL P2 MANUAL%s #%d %s %s fechou=%.2f restante=%.2f pnl_ref=%.2f",
                        tag, ticket, ativo, lado, vol_p2, st["lote_atual"], pnl_ref,
                    )
                    return True
        return False

    async def _processar_parciais_manuais(self, ativo: str, payload: Dict[str, Any]) -> None:
        """Executa saidas parciais 2/1/1 e BE/Trailing nas ordens MANUAIS com lote divisivel."""
        if not PARCIAIS_MANUAIS_ATIVO or not self._parciais_manuais:
            return
        itens = [
            (tk, st) for tk, st in list(self._parciais_manuais.items())
            if str(st.get("ativo") or "").upper() == ativo
        ]
        if not itens:
            return

        seg_map = await self._ler_seguranca_usd()
        seg = self._seguranca_usd_do_ativo(seg_map, ativo)
        be_usd = float(seg.get("break_even_usd") or 0.0)
        ts_gatilho = float(seg.get("trailing_gatilho_usd") or 0.0)
        step, min_lote = self._passo_e_min_lote(ativo)
        mudou = False

        for ticket, st in itens:
            lado = str(st.get("lado") or "").upper()
            if lado not in {"COMPRA", "VENDA"}:
                continue
            preco = _preco_de_saida(payload, lado)
            if preco <= 0:
                continue
            entrada = float(st.get("preco_entrada") or 0.0)
            lote_ini = float(st.get("lote_inicial") or 0.0)
            lote_atual = float(st.get("lote_atual") or 0.0)
            if entrada <= 0 or lote_ini <= 0 or lote_atual < (min_lote * 2.0 - 1e-9):
                continue

            pos_tmp = PosicaoSimulada(
                ativo=ativo,
                lado=lado,
                preco_entrada=entrada,
                stop=0.0,
                alvo=0.0,
                aberto_em="",
                aberto_monotonic=0.0,
                delta=0.0,
                imbalance=0.0,
                regime=None,
                preco_ultimo=preco,
                lote=lote_atual,
                lote_inicial=lote_ini,
                ticket=ticket,
            )

            # Atualiza precos projetados P1/P2 se necessario
            if not st.get("parcial_p1_feita") and be_usd > 0:
                px_p1 = self._preco_para_lucro_usd(pos_tmp, be_usd, lote_ini)
                if px_p1 and px_p1 > 0 and abs(float(st.get("parcial_p1_preco") or 0.0) - px_p1) > 1e-8:
                    st["parcial_p1_preco"] = round(float(px_p1), 6)
                    mudou = True
            if not st.get("parcial_p2_feita") and ts_gatilho > 0:
                px_p2 = self._preco_para_lucro_usd(pos_tmp, ts_gatilho, lote_ini)
                if px_p2 and px_p2 > 0 and abs(float(st.get("parcial_p2_preco") or 0.0) - px_p2) > 1e-8:
                    st["parcial_p2_preco"] = round(float(px_p2), 6)
                    mudou = True

            pnl_ref = self._pnl_usd(pos_tmp, preco, lote=lote_ini)
            if await self._executar_parcial_manual_ticket(
                ticket, st, pos_tmp, pnl_ref, be_usd, ts_gatilho, step, min_lote
            ):
                mudou = True

        if mudou:
            await self._salvar_parciais_manuais()

    async def _processar_parciais_manuais_mt5(self, dados: Dict[str, Any]) -> None:
        """Avalia parciais manuais direto pelo lucro_usd/preco_atual reais do MT5."""
        if not PARCIAIS_MANUAIS_ATIVO or not self._parciais_manuais:
            return
        posicoes = dados.get("posicoes") or []
        if not isinstance(posicoes, list) or not posicoes:
            return
        seg_map = await self._ler_seguranca_usd()
        mudou = False
        for p in posicoes:
            if not isinstance(p, dict):
                continue
            if str(p.get("origem") or "").strip().upper() != "MANUAL":
                continue
            ticket = int(p.get("ticket") or 0)
            st = self._parciais_manuais.get(ticket)
            if not st:
                continue
            ativo = str(st.get("ativo") or "").upper()
            lado = str(st.get("lado") or "").upper()
            entrada = float(st.get("preco_entrada") or 0.0)
            lote_ini = float(st.get("lote_inicial") or 0.0)
            lote_mt5 = float(p.get("lote") or 0.0)
            lote_atual = lote_mt5 if lote_mt5 > 0 else float(st.get("lote_atual") or 0.0)
            step, min_lote = self._passo_e_min_lote(ativo)
            if entrada <= 0 or lote_ini <= 0 or lote_atual < (min_lote * 2.0 - 1e-9):
                continue
            seg = self._seguranca_usd_do_ativo(seg_map, ativo)
            be_usd = float(seg.get("break_even_usd") or 0.0)
            ts_gatilho = float(seg.get("trailing_gatilho_usd") or 0.0)
            lucro_mt5 = float(p.get("lucro_usd") or 0.0)
            pnl_ref = lucro_mt5 * (lote_ini / lote_atual) if lote_atual > 0 else lucro_mt5

            pos_tmp = PosicaoSimulada(
                ativo=ativo, lado=lado, preco_entrada=entrada, stop=0.0, alvo=0.0,
                aberto_em="", aberto_monotonic=0.0, delta=0.0, imbalance=0.0,
                regime=None, preco_ultimo=float(p.get("preco_atual") or entrada),
                lote=lote_atual, lote_inicial=lote_ini, ticket=ticket,
            )

            if await self._executar_parcial_manual_ticket(
                ticket, st, pos_tmp, pnl_ref, be_usd, ts_gatilho, step, min_lote,
                fonte="MT5", lote_mt5=lote_mt5,
            ):
                mudou = True

        if mudou:
            await self._salvar_parciais_manuais()

    async def _atualizar_trailing(self, posicao: PosicaoSimulada) -> bool:
        """Aplica seguranca USD em todos os ativos e o trailing legado (B3/FX)."""
        if posicao.melhor_preco is None:
            return False
        seg_map = await self._ler_seguranca_usd()
        seg = self._seguranca_usd_do_ativo(seg_map, posicao.ativo)
        lote = posicao.lote or await self._lote_para_ativo(posicao.ativo)
        alterou = self._atualizar_seguranca_usd(posicao, seg, lote)
        alterou = self._atualizar_trailing_legado(posicao) or alterou
        return alterou

    async def _fechar(

        self,

        posicao: PosicaoSimulada,

        resultado: str,

        preco: float,

        motivo: str,

        aplicar_slippage: bool = True,

    ) -> None:

        self.abertas.pop(posicao.ativo, None)
        if (
            motivo == "zerar_operador"
            and str(getattr(posicao, "origem", "")).upper() == "MACD_ZERO"
            and MACD_BLOQUEIO_MANUAL_S > 0
        ):
            self._bloqueio_manual_lado[posicao.ativo] = (
                posicao.lado,
                asyncio.get_running_loop().time() + MACD_BLOQUEIO_MANUAL_S,
            )

        agora_mono = asyncio.get_running_loop().time()

        self._fechamento_recente[posicao.ativo] = agora_mono
        if posicao.ticket and int(posicao.ticket) > 0:
            self._tickets_fechados_pendentes[int(posicao.ticket)] = agora_mono

        self._em_absorcao.add(posicao.ativo)

        self.ultima_entrada[posicao.ativo] = agora_mono

        _, _, cooldown_s = await self._resolver_parametros(posicao.ativo)

        if resultado == "ERRO" and motivo != "macd_zero":

            self._cooldown_ate[posicao.ativo] = agora_mono + cooldown_s * max(1.0, COOLDOWN_POS_STOP_MULT)

            self._ultimo_stop_lado[posicao.ativo] = (posicao.lado, agora_mono)

        else:

            self._cooldown_ate[posicao.ativo] = agora_mono + cooldown_s

            self._ultimo_stop_lado.pop(posicao.ativo, None)

        preco_bruto = preco

        if aplicar_slippage:

            preco = _com_slippage(posicao.lado, preco)

        pnl = posicao.pnl_bps(preco)

        # O caminho continua sendo gravado ate o fim da janela; aqui so marca a

        # saida, para o arquivo dizer onde a posicao realmente fechou.

        self._finalizar_rastreador(posicao.rastreador_id, motivo, preco)

        # Toda saida fecha a posicao no MT5 por ZERAR, nao so trailing e

        # stop_financeiro: stop, alvo e timeout tambem saem no simulador e a

        # ordem real pode continuar aberta (SL/TP com preco diferente ou sem

        # SL/TP no timeout). Sem isso as posicoes reais se acumulam no MT5 e o

        # stop financeiro em USD so enxerga uma delas. O zerar manual ja manda

        # o proprio ZERAR, entao fica de fora para nao duplicar.

        if (

            motivo not in {"zerar_operador", "mt5_fechada"}

            and ENVIAR_MT5

        ):

            asyncio.create_task(
                asyncio.to_thread(
                    self._fechar_lado_telemetria_mt5_sync,
                    posicao.ativo,
                    posicao.lado,
                    posicao.ticket,
                )
            )
            logger.info(
                "%s: fechamento isolado (Hedge) enviado ao MT5 para %s %s ticket=%s",
                motivo, posicao.ativo, posicao.lado, posicao.ticket or "-",
            )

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

                "origem": posicao.origem,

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

            if self.giro.ativo:

                mudou_giro, eventos_giro = self.giro.verificar_timeouts()

                for ativo_giro, comandos_giro in eventos_giro:

                    if ENVIAR_MT5 and self._conta_giro_ok():

                        self._enviar_comandos_giro_mt5(ativo_giro, comandos_giro)

                if mudou_giro:

                    await self._salvar_giro()

    # ------------------------------------------------------------- MT5 real

    @staticmethod

    def _resolver_terminal_mt5() -> str:

        """Resolve o terminal64.exe correto para este perfil (MT5_TERMINAL_PATH ou origin.txt)."""

        mt5_path = os.getenv("MT5_TERMINAL_PATH", "").strip()

        if mt5_path and os.path.isfile(mt5_path):

            return mt5_path

        # Deriva automaticamente de DIR_MT5_ARQUIVOS (.../Terminal/<HASH>/MQL5/Files -> origin.txt)

        try:

            base_terminal = os.path.dirname(os.path.dirname(os.path.abspath(DIR_MT5_ARQUIVOS)))

            origin_file = os.path.join(base_terminal, "origin.txt")

            if os.path.isfile(origin_file):

                with open(origin_file, "rb") as fh:

                    raw = fh.read()

                try:

                    pasta = raw.decode("utf-16").strip().lstrip("\ufeff")

                except Exception:

                    pasta = raw.decode("utf-8", errors="ignore").strip().lstrip("\ufeff")

                candidato = os.path.join(pasta, "terminal64.exe")

                if os.path.isfile(candidato):

                    return candidato

        except OSError:

            pass

        return mt5_path

    @staticmethod

    @staticmethod
    def _classificar_origem_posicao(simbolo: str, magic: int, comentario: str) -> str:
        """Origem de uma posicao aberta: TENDENCIA_NOVA, GIRO, MACD, TELEMETRIA ou MANUAL."""
        sym = str(simbolo or "").strip().upper()
        cm = str(comentario or "").lower()
        if magic == MAGIC_TENDENCIA_NOVA or "tendencianova" in cm:
            return "TENDENCIA_NOVA"
        if magic >= 20500000 or "giro" in cm:
            return "GIRO"
        if magic > 0:
            return "MACD" if sym in MACD_ZERO_ATIVOS else "TELEMETRIA"
        return "MANUAL"

    @staticmethod
    def _classificar_origem_deal(deal: Any, abertura: Optional[Dict[str, Any]] = None) -> str:
        """Origem de um deal de fechamento, olhando tambem a abertura da posicao."""
        ab = abertura or {}
        mg_d = int(getattr(deal, "magic", 0) or 0)
        mg_a = int(ab.get("magic") or 0)
        cm_d = str(getattr(deal, "comment", "") or "").lower()
        cm_a = str(ab.get("comment") or "").lower()
        if (
            mg_d == MAGIC_TENDENCIA_NOVA
            or mg_a == MAGIC_TENDENCIA_NOVA
            or "tendencianova" in cm_d
            or "tendencianova" in cm_a
        ):
            return "TENDENCIA_NOVA"
        if mg_d >= 20500000 or mg_a >= 20500000 or "giro" in cm_d or "giro" in cm_a:
            return "GIRO"
        sym_d = str(getattr(deal, "symbol", "") or "").strip().upper()
        if mg_d > 0 or mg_a > 0 or "pontemacb3" in cm_a:
            return "MACD" if sym_d in MACD_ZERO_ATIVOS else "TELEMETRIA"
        return "MANUAL"

    @staticmethod
    def _estimar_offset_servidor_mt5(
        conta: Any, lista: List[Dict[str, Any]], mt5: Any, agora_utc_ts: float
    ) -> int:
        """Fuso do relogio do servidor MT5 em segundos (XP/B3 = UTC-3; Tickmill = UTC+2/+3)."""
        moeda_conta = str(getattr(conta, "currency", "") or "").strip().upper() if conta else ""
        srv_conta = str(getattr(conta, "server", "") or "").strip().upper() if conta else ""
        eh_b3_env = (
            str(_ENV_FILE or "").lower().endswith(".env.b3")
            or str(DIR_CAMINHOS).lower().endswith("caminhos_b3")
            or moeda_conta == "BRL"
            or "XP" in srv_conta
        )
        if eh_b3_env:
            return -3 * 3600
        offset_srv = 2 * 3600
        candidatos_tick = [item["simbolo"] for item in lista[:1]] + ["XAUUSD", "EURUSD", "GBPUSD", "AUDUSD"]
        for sym_tk in candidatos_tick:
            tk_ref = mt5.symbol_info_tick(sym_tk)
            if tk_ref is not None and int(getattr(tk_ref, "time", 0) or 0) > 0:
                diff_s = float(tk_ref.time) - agora_utc_ts
                off_cand = int(round(diff_s / 3600.0) * 3600)
                # So confia no tick se estiver fresco (<= 5 min da hora cheia) e em fuso valido
                if abs(off_cand) <= 4 * 3600 and abs(diff_s - off_cand) <= 300.0:
                    return off_cand
        return offset_srv

    @classmethod
    def _resumir_deals_do_dia(
        cls, deals_brutos: List[Any], ini_srv_ts: float, offset_srv: int
    ) -> Dict[str, Any]:
        """Resume deals desde 00:00 BRT: realizado, comissao, wins/losses e negocios."""
        aberturas_pos: Dict[int, Dict[str, Any]] = {}
        for d in deals_brutos:
            if int(getattr(d, "entry", -1)) == 0 and int(getattr(d, "type", -1)) in (0, 1):
                pid = int(getattr(d, "position_id", 0) or 0)
                if pid > 0:
                    aberturas_pos[pid] = {
                        "magic": int(getattr(d, "magic", 0) or 0),
                        "comment": str(getattr(d, "comment", "") or ""),
                        "price": float(getattr(d, "price", 0.0) or 0.0),
                        "type": int(getattr(d, "type", -1)),
                    }

        realizado = 0.0
        comissao = 0.0
        fechados = 0
        wins = 0
        losses = 0
        por_ativo: Dict[str, Dict[str, Any]] = {}
        por_origem: Dict[str, Dict[str, Any]] = {
            origem: {"realizado": 0.0, "comissao": 0.0, "fechados": 0, "wins": 0, "losses": 0}
            for origem in ("MACD", "TELEMETRIA", "GIRO", "MANUAL", "TENDENCIA_NOVA")
        }
        negocios: List[Dict[str, Any]] = []

        for d in deals_brutos:
            if int(getattr(d, "type", -1)) not in (0, 1):
                continue
            d_time = float(getattr(d, "time", 0) or 0.0)
            if d_time < ini_srv_ts:
                continue
            sym_d = str(getattr(d, "symbol", "") or "").strip().upper()
            prof = float(getattr(d, "profit", 0.0) or 0.0)
            comm = float(getattr(d, "commission", 0.0) or 0.0)
            swap = float(getattr(d, "swap", 0.0) or 0.0)
            liq = prof + comm + swap
            pid = int(getattr(d, "position_id", 0) or 0)
            origem = cls._classificar_origem_deal(d, aberturas_pos.get(pid))
            realizado += liq
            comissao += comm
            st_a = por_ativo.setdefault(
                sym_d,
                {
                    "realizado": 0.0, "comissao": 0.0, "fechados": 0, "wins": 0, "losses": 0,
                    "macd": 0, "telemetria": 0, "giro": 0, "manual": 0, "tendencia_nova": 0,
                    "ultimo_preco": None, "ultima_origem": None, "ultimo_ts": None,
                },
            )
            st_a["realizado"] += liq
            st_a["comissao"] += comm
            st_o = por_origem.setdefault(
                origem,
                {"realizado": 0.0, "comissao": 0.0, "fechados": 0, "wins": 0, "losses": 0},
            )
            st_o["realizado"] += liq
            st_o["comissao"] += comm
            if int(getattr(d, "entry", -1)) not in (1, 2, 3):
                continue
            fechados += 1
            st_a["fechados"] += 1
            st_o["fechados"] += 1
            st_a[origem.lower()] = int(st_a.get(origem.lower()) or 0) + 1
            if liq > 0:
                wins += 1
                st_a["wins"] += 1
                st_o["wins"] += 1
            elif liq < 0:
                losses += 1
                st_a["losses"] += 1
                st_o["losses"] += 1
            ab = aberturas_pos.get(pid) or {}
            px_saida = float(getattr(d, "price", 0.0) or 0.0)
            px_ent = float(ab.get("price") or 0.0)
            # Lado original da posicao: no fechamento (entry=OUT), deal type=1 (SELL) fechou COMPRA
            if ab.get("type") in (0, 1):
                lado_pos = "COMPRA" if ab["type"] == 0 else "VENDA"
            else:
                lado_pos = "COMPRA" if int(getattr(d, "type", 0)) == 1 else "VENDA"
            ts_iso = datetime.fromtimestamp(d_time - offset_srv, timezone.utc).isoformat()
            st_a["ultimo_preco"] = px_saida if px_saida > 0 else st_a["ultimo_preco"]
            st_a["ultima_origem"] = origem
            st_a["ultimo_ts"] = ts_iso
            negocios.append({
                "ticket": int(getattr(d, "ticket", 0) or 0),
                "position_id": pid,
                "ts": ts_iso,
                "ativo": sym_d,
                "lado": lado_pos,
                "origem": origem,
                "lote": round(float(getattr(d, "volume", 0.0) or 0.0), 4),
                "preco_entrada": px_ent if px_ent > 0 else None,
                "preco_saida": px_saida if px_saida > 0 else None,
                "bruto": round(prof, 2),
                "comissao": round(comm, 2),
                "swap": round(swap, 2),
                "liquido": round(liq, 2),
                "resultado": "ACERTO" if liq > 0 else ("ERRO" if liq < 0 else "ZERO"),
                "comentario": str(getattr(d, "comment", "") or ""),
            })

        for st in list(por_ativo.values()) + list(por_origem.values()):
            st["realizado"] = round(st["realizado"], 2)
            st["comissao"] = round(st["comissao"], 2)
        negocios.sort(key=lambda item: (item["ts"], item["ticket"]))
        return {
            "realizado": round(realizado, 2),
            "comissao": round(comissao, 2),
            "fechados": fechados,
            "wins": wins,
            "losses": losses,
            "por_ativo": por_ativo,
            "por_origem": por_origem,
            "negocios": negocios[-200:],
        }

    @staticmethod
    @_com_lock_mt5
    def _ler_mt5() -> Optional[Dict[str, Any]]:
        """Le conta, saldo e posicoes reais do terminal MT5 (leitura apenas)."""
        try:
            import MetaTrader5 as mt5
        except ImportError:
            return None
        inicializou_agora = False
        if mt5.terminal_info() is None or mt5.account_info() is None:
            mt5_path = ExecutorSimulado._resolver_terminal_mt5()
            ok_init = mt5.initialize(path=mt5_path) if mt5_path else mt5.initialize()
            if not ok_init:
                return None
            inicializou_agora = True
        try:
            conta = mt5.account_info()
            posicoes = mt5.positions_get() or []
            ordens_mt5 = mt5.orders_get() or []
            lista = [
                {
                    "ticket": int(p.ticket),
                    "simbolo": str(p.symbol),
                    "ativo": str(p.symbol).strip().upper(),
                    "lado": "COMPRA" if int(p.type) == 0 else "VENDA",
                    "lote": float(p.volume),
                    "preco_entrada": float(p.price_open),
                    "preco_atual": float(p.price_current),
                    "stop": float(p.sl),
                    "alvo": float(p.tp),
                    "lucro_usd": round(float(p.profit), 2),
                    "swap_usd": round(float(p.swap), 2),
                    "aberto_em": int(p.time),
                    "magic": int(getattr(p, "magic", 0)),
                    "comentario": str(getattr(p, "comment", "") or ""),
                    "origem": ExecutorSimulado._classificar_origem_posicao(
                        p.symbol, int(getattr(p, "magic", 0)), getattr(p, "comment", "")
                    ),
                }
                for p in posicoes
            ]
            tipos_ordem = {
                2: "BUY LIMIT", 3: "SELL LIMIT", 4: "BUY STOP",
                5: "SELL STOP", 6: "BUY STOP LIMIT", 7: "SELL STOP LIMIT",
            }
            lista_ordens = [
                {
                    "ticket": int(o.ticket),
                    "simbolo": str(o.symbol),
                    "ativo": str(o.symbol).strip().upper(),
                    "tipo": tipos_ordem.get(int(o.type), f"ORDEM_{int(o.type)}"),
                    "lote": float(getattr(o, "volume_current", getattr(o, "volume_initial", 0.0))),
                    "preco_abertura": float(o.price_open),
                    "stop": float(o.sl),
                    "alvo": float(o.tp),
                    "magic": int(getattr(o, "magic", 0)),
                }
                for o in ordens_mt5
            ]
            flut_total = round(sum(item["lucro_usd"] + item["swap_usd"] for item in lista), 2)
            agora_brt = datetime.now(TZ_BRT)
            ini_brt_utc = agora_brt.replace(hour=0, minute=0, second=0, microsecond=0).astimezone(timezone.utc)
            agora_utc_ts = time.time()
            moeda_conta = str(getattr(conta, "currency", "") or "").strip().upper() if conta else ""
            offset_srv = ExecutorSimulado._estimar_offset_servidor_mt5(conta, lista, mt5, agora_utc_ts)
            ini_srv_ts = ini_brt_utc.timestamp() + offset_srv
            # Folga de 24h para mapear abertura (magic/comment/preco) de posicoes abertas ontem e fechadas hoje
            deals_brutos = mt5.history_deals_get(
                datetime.fromtimestamp(ini_srv_ts - 86400.0, timezone.utc),
                datetime.fromtimestamp(agora_utc_ts + offset_srv + 7200.0, timezone.utc),
            ) or []
            resumo = ExecutorSimulado._resumir_deals_do_dia(deals_brutos, ini_srv_ts, offset_srv)
            if not moeda_conta:
                moeda_conta = "BRL" if offset_srv == -3 * 3600 else "USD"
            return {
                "conta": int(conta.login) if conta else None,
                "moeda": moeda_conta,
                "saldo": round(float(conta.balance), 2) if conta else None,
                "equity": round(float(conta.equity), 2) if conta else None,
                "posicoes": lista,
                "ordens": lista_ordens,
                "pnl_total_usd": flut_total,
                "dia": {
                    "data_brt": agora_brt.strftime("%Y-%m-%d"),
                    "realizado": resumo["realizado"],
                    "comissao": resumo["comissao"],
                    "flutuante": flut_total,
                    "liquido": round(resumo["realizado"] + flut_total, 2),
                    "fechados": resumo["fechados"],
                    "wins": resumo["wins"],
                    "losses": resumo["losses"],
                    "por_ativo": resumo["por_ativo"],
                    "por_origem": resumo["por_origem"],
                    "negocios": resumo["negocios"],
                },
                "atualizado_em": _agora().isoformat(),
                "offset_servidor_s": int(offset_srv),
            }
        finally:
            if inicializou_agora:
                mt5.shutdown()


    @staticmethod
    @_com_lock_mt5
    def _modificar_sltp_ticket_mt5_sync(
        ticket: int, sl: Optional[float] = None, tp: Optional[float] = None
    ) -> Dict[str, Any]:
        """Altera SL e/ou TP de uma posicao especifica no MT5 (100% conta DEMO)."""
        if ticket <= 0:
            return {"ok": False, "erro": "Ticket invalido"}
        try:
            import MetaTrader5 as mt5
        except ImportError:
            return {"ok": False, "erro": "Biblioteca MetaTrader5 indisponivel"}

        inicializou_agora = False
        if mt5.terminal_info() is None or mt5.account_info() is None:
            mt5_path = ExecutorSimulado._resolver_terminal_mt5()
            ok_init = mt5.initialize(path=mt5_path) if mt5_path else mt5.initialize()
            if not ok_init:
                return {"ok": False, "erro": f"MT5 initialize falhou: {mt5.last_error()}"}
            inicializou_agora = True
        try:
            conta = mt5.account_info()
            if conta is None:
                return {"ok": False, "erro": "Conta MT5 indisponivel"}
            if int(getattr(conta, "trade_mode", 2)) == 2:
                return {"ok": False, "erro": "BLOQUEADO: conta REAL"}
            conta_demo = os.getenv("EXECUTOR_CONTA_DEMO", "").strip()
            if conta_demo and str(conta.login) != conta_demo:
                return {"ok": False, "erro": f"BLOQUEADO: conta {conta.login} != DEMO {conta_demo}"}

            posicoes = mt5.positions_get(ticket=int(ticket)) or []
            if not posicoes:
                return {"ok": False, "erro": f"Posicao #{ticket} nao encontrada (pode ja ter fechado)"}
            p = posicoes[0]
            sym = str(p.symbol)
            sym_up = sym.strip().upper()
            info = mt5.symbol_info(sym)
            tk = mt5.symbol_info_tick(sym)
            digits = int(getattr(info, "digits", 5) or 5) if info else 5
            tick_sz = float(getattr(info, "trade_tick_size", 0.0) or 0.0) if info else 0.0
            tick_b3 = _tick_size_b3(sym_up)
            passo = tick_b3 if tick_b3 > 0 else tick_sz

            def _norm(val: float) -> float:
                if val <= 0:
                    return 0.0
                if passo > 0:
                    return round(round(val / passo) * passo, digits)
                return round(val, digits)

            novo_sl = _norm(float(sl)) if sl is not None else float(p.sl or 0.0)
            novo_tp = _norm(float(tp)) if tp is not None else float(p.tp or 0.0)
            eh_compra = int(p.type) == 0
            point = float(getattr(info, "point", 0.0) or 0.0) if info else 0.0
            stops_pts = int(getattr(info, "trade_stops_level", 0) or 0) if info else 0
            min_dist = stops_pts * point

            if tk is not None:
                bid = float(tk.bid or 0.0)
                ask = float(tk.ask or 0.0)
                if sl is not None and novo_sl > 0:
                    if eh_compra and bid > 0 and novo_sl >= bid - min_dist:
                        return {"ok": False, "erro": f"Stop ({novo_sl}) deve ficar abaixo do preco atual ({bid})"}
                    if (not eh_compra) and ask > 0 and novo_sl <= ask + min_dist:
                        return {"ok": False, "erro": f"Stop ({novo_sl}) deve ficar acima do preco atual ({ask})"}
                if tp is not None and novo_tp > 0:
                    if eh_compra and bid > 0 and novo_tp <= bid + min_dist:
                        return {"ok": False, "erro": f"Alvo ({novo_tp}) deve ficar acima do preco atual ({bid})"}
                    if (not eh_compra) and ask > 0 and novo_tp >= ask - min_dist:
                        return {"ok": False, "erro": f"Alvo ({novo_tp}) deve ficar abaixo do preco atual ({ask})"}

            req = {
                "action": mt5.TRADE_ACTION_SLTP,
                "position": int(p.ticket),
                "symbol": sym,
                "sl": novo_sl,
                "tp": novo_tp,
                "magic": int(getattr(p, "magic", 0) or 0),
            }
            res = mt5.order_send(req)
            if res is not None and int(getattr(res, "retcode", -1)) in (
                mt5.TRADE_RETCODE_DONE,
                mt5.TRADE_RETCODE_NO_CHANGES,
            ):
                logger.info(
                    "MT5 SL/TP manual grafico #%d %s sl=%.5f tp=%.5f",
                    int(p.ticket), sym_up, novo_sl, novo_tp,
                )
                return {"ok": True, "ticket": int(p.ticket), "ativo": sym_up, "sl": novo_sl, "tp": novo_tp}
            msg = getattr(res, "comment", None) if res is not None else str(mt5.last_error())
            ret = int(getattr(res, "retcode", -1)) if res is not None else -1
            return {"ok": False, "ticket": int(p.ticket), "erro": f"{msg} (retcode={ret})"}
        finally:
            if inicializou_agora:
                mt5.shutdown()

    @staticmethod
    def _fechar_lado_telemetria_mt5_sync(
        ativo: str,
        lado: Optional[str] = None,
        ticket: Optional[int] = None,
    ) -> Dict[str, Any]:
        """Fecha apenas o ticket (ou somente o lado de Telemetria) sem tocar no lado oposto nem em manuais/Giro."""
        if ticket and int(ticket) > 0:
            return ExecutorSimulado._fechar_ticket_mt5_sync(int(ticket))
        sym_up = (ativo or "").strip().upper()
        if not sym_up:
            return {"ok": False, "erro": "Ativo invalido"}
        try:
            import MetaTrader5 as mt5
        except ImportError:
            return {"ok": False, "erro": "Biblioteca MetaTrader5 indisponivel"}

        with _MT5_LOCK:
            if mt5.terminal_info() is None or mt5.account_info() is None:
                mt5_path = ExecutorSimulado._resolver_terminal_mt5()
                ok_init = mt5.initialize(path=mt5_path) if mt5_path else mt5.initialize()
                if not ok_init:
                    return {"ok": False, "erro": f"MT5 initialize falhou: {mt5.last_error()}"}
            conta = mt5.account_info()
            if conta is None or int(getattr(conta, "trade_mode", 2)) == 2:
                return {"ok": False, "erro": "BLOQUEADO: conta REAL ou indisponivel"}
            conta_demo = os.getenv("EXECUTOR_CONTA_DEMO", "").strip()
            if conta_demo and str(conta.login) != conta_demo:
                return {"ok": False, "erro": f"BLOQUEADO: conta {conta.login} != DEMO {conta_demo}"}

            lado_up = str(lado or "").strip().upper()
            tipo_esp = 0 if lado_up == "COMPRA" else (1 if lado_up == "VENDA" else None)
            posicoes = []
            for p in (mt5.positions_get(symbol=sym_up) or []):
                mg = int(getattr(p, "magic", 0) or 0)
                cm = str(getattr(p, "comment", "") or "").lower()
                if mg <= 0 or "giro" in cm or mg >= 20500000:
                    continue
                if tipo_esp is not None and int(getattr(p, "type", -1)) != tipo_esp:
                    continue
                posicoes.append(p)
            if not posicoes:
                return {"ok": True, "fechadas": 0}

            info = mt5.symbol_info(sym_up)
            fillings = ExecutorSimulado._fillings_mt5(mt5, info)
            fechadas = 0
            for p in posicoes:
                tk = mt5.symbol_info_tick(str(p.symbol))
                if tk is None:
                    continue
                eh_compra = int(p.type) == 0
                px = float(tk.bid if eh_compra else tk.ask)
                tp_fech = mt5.ORDER_TYPE_SELL if eh_compra else mt5.ORDER_TYPE_BUY
                for fill in fillings:
                    req = {
                        "action": mt5.TRADE_ACTION_DEAL,
                        "position": int(p.ticket),
                        "symbol": str(p.symbol),
                        "volume": float(p.volume),
                        "type": tp_fech,
                        "price": px,
                        "deviation": 30,
                        "magic": int(getattr(p, "magic", 0) or 0),
                        "comment": "FecharTelHedge",
                        "type_time": mt5.ORDER_TIME_GTC,
                        "type_filling": fill,
                    }
                    res = mt5.order_send(req)
                    if res is not None and int(getattr(res, "retcode", -1)) in (
                        mt5.TRADE_RETCODE_DONE,
                        mt5.TRADE_RETCODE_DONE_PARTIAL,
                    ):
                        fechadas += 1
                        break
            return {"ok": fechadas > 0, "fechadas": fechadas}

    @staticmethod
    @_com_lock_mt5
    def _fechar_ticket_mt5_sync(ticket: int) -> Dict[str, Any]:
        """Fecha a mercado uma posicao especifica no MT5 pelo ticket (100% conta DEMO)."""
        if ticket <= 0:
            return {"ok": False, "erro": "Ticket invalido"}
        try:
            import MetaTrader5 as mt5
        except ImportError:
            return {"ok": False, "erro": "Biblioteca MetaTrader5 indisponivel"}

        inicializou_agora = False
        if mt5.terminal_info() is None or mt5.account_info() is None:
            mt5_path = ExecutorSimulado._resolver_terminal_mt5()
            ok_init = mt5.initialize(path=mt5_path) if mt5_path else mt5.initialize()
            if not ok_init:
                return {"ok": False, "erro": f"MT5 initialize falhou: {mt5.last_error()}"}
            inicializou_agora = True
        try:
            conta = mt5.account_info()
            if conta is None:
                return {"ok": False, "erro": "Conta MT5 indisponivel"}
            if int(getattr(conta, "trade_mode", 2)) == 2:
                return {"ok": False, "erro": "BLOQUEADO: conta REAL"}
            conta_demo = os.getenv("EXECUTOR_CONTA_DEMO", "").strip()
            if conta_demo and str(conta.login) != conta_demo:
                return {"ok": False, "erro": f"BLOQUEADO: conta {conta.login} != DEMO {conta_demo}"}

            posicoes = mt5.positions_get(ticket=int(ticket)) or []
            if not posicoes:
                return {"ok": False, "erro": f"Posicao #{ticket} nao encontrada"}
            p = posicoes[0]
            sym = str(p.symbol)
            sym_up = sym.strip().upper()
            info = mt5.symbol_info(sym)
            tk = mt5.symbol_info_tick(sym)
            if tk is None:
                return {"ok": False, "erro": f"Sem cotacao para {sym_up}"}

            eh_compra = int(p.type) == 0
            tipo_fech = mt5.ORDER_TYPE_SELL if eh_compra else mt5.ORDER_TYPE_BUY
            preco = float(tk.bid if eh_compra else tk.ask)
            fill_mask = int(getattr(info, "filling_mode", 0) or 0) if info else 0
            fillings = []
            if (fill_mask & 2) != 0:
                fillings.append(mt5.ORDER_FILLING_IOC)
            if (fill_mask & 1) != 0:
                fillings.append(mt5.ORDER_FILLING_FOK)
            fillings.append(mt5.ORDER_FILLING_RETURN)
            # Garante ordem unica sem duplicatas
            fillings = list(dict.fromkeys(fillings + [mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_FOK]))

            ultimo_erro = "falha desconhecida"
            for fill in fillings:
                req = {
                    "action": mt5.TRADE_ACTION_DEAL,
                    "position": int(p.ticket),
                    "symbol": sym,
                    "volume": float(p.volume),
                    "type": tipo_fech,
                    "price": preco,
                    "deviation": 30,
                    "magic": int(getattr(p, "magic", 0) or 0),
                    "comment": "FecharGrafico",
                    "type_time": mt5.ORDER_TIME_GTC,
                    "type_filling": fill,
                }
                res = mt5.order_send(req)
                if res is not None and int(getattr(res, "retcode", -1)) in (
                    mt5.TRADE_RETCODE_DONE,
                    mt5.TRADE_RETCODE_DONE_PARTIAL,
                ):
                    mg_p = int(getattr(p, "magic", 0) or 0)
                    cm_p = str(getattr(p, "comment", "") or "").upper()
                    eh_giro_p = (mg_p >= 20500000) or ("GIRO" in cm_p)
                    eh_tele_p = (not eh_giro_p) and (mg_p > 0 or "PONTEMACB3" in cm_p)
                    preco_deal = preco
                    try:
                        deals_pos = mt5.history_deals_get(position=int(p.ticket)) or []
                        saidas = [
                            d for d in deals_pos
                            if int(getattr(d, "entry", -1)) in (1, 2, 3)
                        ]
                        if saidas:
                            saidas.sort(key=lambda d: int(getattr(d, "time_msc", getattr(d, "time", 0)) or 0))
                            preco_deal = float(getattr(saidas[-1], "price", preco) or preco)
                    except Exception:
                        preco_deal = preco
                    logger.info(
                        "MT5 posicao #%d %s fechada pelo grafico @ deal=%.5f (enviado=%.5f)",
                        int(p.ticket), sym_up, preco_deal, preco,
                    )
                    return {
                        "ok": True,
                        "ticket": int(p.ticket),
                        "ativo": sym_up,
                        "preco": preco_deal,
                        "eh_giro": eh_giro_p,
                        "eh_telemetria": eh_tele_p,
                    }
                msg = getattr(res, "comment", None) if res is not None else str(mt5.last_error())
                ret = int(getattr(res, "retcode", -1)) if res is not None else -1
                ultimo_erro = f"{msg} (retcode={ret})"
                if ret not in (10030,):  # 10030 = unsupported filling mode -> tenta o proximo
                    break
            return {"ok": False, "ticket": int(p.ticket), "erro": ultimo_erro}
        finally:
            if inicializou_agora:
                mt5.shutdown()

    @staticmethod
    def _normalizar_preco_mt5(val: float, passo: float, digits: int) -> float:
        if val <= 0:
            return 0.0
        if passo > 0:
            return round(round(val / passo) * passo, digits)
        return round(val, digits)

    @staticmethod
    def _normalizar_volume_mt5(vol: float, info: Any) -> float:
        vmin = float(getattr(info, "volume_min", 0.01) or 0.01) if info else 0.01
        vmax = float(getattr(info, "volume_max", 100.0) or 100.0) if info else 100.0
        vstep = float(getattr(info, "volume_step", 0.01) or 0.01) if info else 0.01
        v = max(vmin, min(vmax, float(vol or 0.0)))
        if vstep > 0:
            passos = round((v - vmin) / vstep)
            v = vmin + passos * vstep
        casas = 0 if vstep >= 1.0 else (1 if vstep >= 0.1 else (2 if vstep >= 0.01 else 3))
        return round(max(vmin, min(vmax, v)), casas)

    @staticmethod
    def _fillings_mt5(mt5: Any, info: Any) -> List[int]:
        fill_mask = int(getattr(info, "filling_mode", 0) or 0) if info else 0
        fillings: List[int] = []
        if (fill_mask & 2) != 0:
            fillings.append(mt5.ORDER_FILLING_IOC)
        if (fill_mask & 1) != 0:
            fillings.append(mt5.ORDER_FILLING_FOK)
        fillings.append(mt5.ORDER_FILLING_RETURN)
        return list(dict.fromkeys(fillings + [mt5.ORDER_FILLING_IOC, mt5.ORDER_FILLING_FOK]))

    @staticmethod
    @_com_lock_mt5
    def _enviar_ordem_manual_mt5_sync(
        ativo: str,
        lado: str,
        volume: float,
        modo: str = "MERCADO",
        preco_alvo: float = 0.0,
        sl_dist: float = 0.0,
        tp_dist: float = 0.0,
    ) -> Dict[str, Any]:
        """Envia ordem MANUAL (magic=0) a mercado ou pendente Limit/Stop no MT5 (100% DEMO)."""
        sym_up = (ativo or "").strip().upper()
        lado_up = (lado or "").strip().upper()
        modo_up = (modo or "MERCADO").strip().upper()
        if not sym_up or lado_up not in ("COMPRA", "VENDA"):
            return {"ok": False, "erro": "Ativo ou lado invalido"}
        try:
            import MetaTrader5 as mt5
        except ImportError:
            return {"ok": False, "erro": "Biblioteca MetaTrader5 indisponivel"}

        inicializou_agora = False
        if mt5.terminal_info() is None or mt5.account_info() is None:
            mt5_path = ExecutorSimulado._resolver_terminal_mt5()
            ok_init = mt5.initialize(path=mt5_path) if mt5_path else mt5.initialize()
            if not ok_init:
                return {"ok": False, "erro": f"MT5 initialize falhou: {mt5.last_error()}"}
            inicializou_agora = True
        try:
            conta = mt5.account_info()
            if conta is None:
                return {"ok": False, "erro": "Conta MT5 indisponivel"}
            if int(getattr(conta, "trade_mode", 2)) == 2:
                return {"ok": False, "erro": "BLOQUEADO: conta REAL"}
            conta_demo = os.getenv("EXECUTOR_CONTA_DEMO", "").strip()
            if conta_demo and str(conta.login) != conta_demo:
                return {"ok": False, "erro": f"BLOQUEADO: conta {conta.login} != DEMO {conta_demo}"}

            mt5.symbol_select(sym_up, True)
            info = mt5.symbol_info(sym_up)
            tk = mt5.symbol_info_tick(sym_up)
            if info is None or tk is None:
                return {"ok": False, "erro": f"Sem dados/cotacao para {sym_up}"}

            digits = int(getattr(info, "digits", 5) or 5)
            tick_sz = float(getattr(info, "trade_tick_size", 0.0) or 0.0)
            tick_b3 = _tick_size_b3(sym_up)
            passo = tick_b3 if tick_b3 > 0 else tick_sz
            point = float(getattr(info, "point", 0.0) or 0.0)
            stops_pts = int(getattr(info, "trade_stops_level", 0) or 0)
            min_dist = stops_pts * point
            vol = ExecutorSimulado._normalizar_volume_mt5(volume, info)
            eh_compra = lado_up == "COMPRA"
            bid = float(tk.bid or 0.0)
            ask = float(tk.ask or 0.0)
            ref_px = ask if eh_compra else bid
            if ref_px <= 0:
                ref_px = float(tk.last or 0.0)
            if ref_px <= 0:
                return {"ok": False, "erro": f"Preco invalido para {sym_up}"}

            sl_d = max(0.0, float(sl_dist or 0.0))
            tp_d = max(0.0, float(tp_dist or 0.0))
            sinal = 1.0 if eh_compra else -1.0

            if modo_up == "PENDENTE":
                px_pend = ExecutorSimulado._normalizar_preco_mt5(float(preco_alvo or 0.0), passo, digits)
                if px_pend <= 0:
                    return {"ok": False, "erro": "Informe o preco da ordem pendente"}
                if eh_compra:
                    tipo_ord = mt5.ORDER_TYPE_BUY_LIMIT if px_pend < ref_px else mt5.ORDER_TYPE_BUY_STOP
                else:
                    tipo_ord = mt5.ORDER_TYPE_SELL_LIMIT if px_pend > ref_px else mt5.ORDER_TYPE_SELL_STOP
                sl_px = ExecutorSimulado._normalizar_preco_mt5(px_pend - sinal * sl_d, passo, digits) if sl_d > 0 else 0.0
                tp_px = ExecutorSimulado._normalizar_preco_mt5(px_pend + sinal * tp_d, passo, digits) if tp_d > 0 else 0.0
                req = {
                    "action": mt5.TRADE_ACTION_PENDING,
                    "symbol": str(info.name),
                    "volume": vol,
                    "type": tipo_ord,
                    "price": px_pend,
                    "sl": sl_px,
                    "tp": tp_px,
                    "magic": 0,
                    "comment": "BoletaManual",
                    "type_time": mt5.ORDER_TIME_GTC,
                    "type_filling": ExecutorSimulado._fillings_mt5(mt5, info)[0],
                }
                res = mt5.order_send(req)
                if res is not None and int(getattr(res, "retcode", -1)) in (
                    mt5.TRADE_RETCODE_DONE,
                    mt5.TRADE_RETCODE_PLACED,
                ):
                    tipo_nome = {
                        mt5.ORDER_TYPE_BUY_LIMIT: "BUY LIMIT",
                        mt5.ORDER_TYPE_BUY_STOP: "BUY STOP",
                        mt5.ORDER_TYPE_SELL_LIMIT: "SELL LIMIT",
                        mt5.ORDER_TYPE_SELL_STOP: "SELL STOP",
                    }.get(tipo_ord, "PENDENTE")
                    logger.info(
                        "BOLETA MANUAL PENDENTE %s %s %g @ %.5f sl=%.5f tp=%.5f ticket=%s",
                        sym_up, tipo_nome, vol, px_pend, sl_px, tp_px, getattr(res, "order", 0),
                    )
                    return {
                        "ok": True,
                        "ativo": sym_up,
                        "modo": "PENDENTE",
                        "tipo": tipo_nome,
                        "volume": vol,
                        "preco": px_pend,
                        "sl": sl_px,
                        "tp": tp_px,
                        "ticket": int(getattr(res, "order", 0) or 0),
                    }
                msg = getattr(res, "comment", None) if res is not None else str(mt5.last_error())
                ret = int(getattr(res, "retcode", -1)) if res is not None else -1
                return {"ok": False, "erro": f"{msg} (retcode={ret})"}

            def _montar_sl_tp(px_base: float, bid_ref: float, ask_ref: float) -> tuple[float, float]:
                sl_v = ExecutorSimulado._normalizar_preco_mt5(px_base - sinal * sl_d, passo, digits) if sl_d > 0 else 0.0
                tp_v = ExecutorSimulado._normalizar_preco_mt5(px_base + sinal * tp_d, passo, digits) if tp_d > 0 else 0.0
                if sl_v > 0 and min_dist > 0:
                    if eh_compra and sl_v >= (bid_ref or px_base) - min_dist:
                        sl_v = ExecutorSimulado._normalizar_preco_mt5((bid_ref or px_base) - min_dist - max(passo, point), passo, digits)
                    if (not eh_compra) and sl_v <= (ask_ref or px_base) + min_dist:
                        sl_v = ExecutorSimulado._normalizar_preco_mt5((ask_ref or px_base) + min_dist + max(passo, point), passo, digits)
                if tp_v > 0 and min_dist > 0:
                    if eh_compra and tp_v <= (bid_ref or px_base) + min_dist:
                        tp_v = ExecutorSimulado._normalizar_preco_mt5((bid_ref or px_base) + min_dist + max(passo, point), passo, digits)
                    if (not eh_compra) and tp_v >= (ask_ref or px_base) - min_dist:
                        tp_v = ExecutorSimulado._normalizar_preco_mt5((ask_ref or px_base) - min_dist - max(passo, point), passo, digits)
                return sl_v, tp_v

            tipo_ord = mt5.ORDER_TYPE_BUY if eh_compra else mt5.ORDER_TYPE_SELL
            ultimo_erro = "falha desconhecida"
            fillings = ExecutorSimulado._fillings_mt5(mt5, info)
            px_exec = ExecutorSimulado._normalizar_preco_mt5(ref_px, passo, digits)
            sl_px, tp_px = _montar_sl_tp(px_exec, bid, ask)

            for tentativa in range(3):
                if tentativa > 0:
                    tk_novo = mt5.symbol_info_tick(sym_up)
                    if tk_novo is not None:
                        bid = float(tk_novo.bid or bid)
                        ask = float(tk_novo.ask or ask)
                        ref_novo = (ask if eh_compra else bid) or float(tk_novo.last or ref_px)
                        if ref_novo > 0:
                            px_exec = ExecutorSimulado._normalizar_preco_mt5(ref_novo, passo, digits)
                            sl_px, tp_px = _montar_sl_tp(px_exec, bid, ask)

                requote = False
                for fill in fillings:
                    req = {
                        "action": mt5.TRADE_ACTION_DEAL,
                        "symbol": str(info.name),
                        "volume": vol,
                        "type": tipo_ord,
                        "price": px_exec,
                        "sl": sl_px,
                        "tp": tp_px,
                        "deviation": 30,
                        "magic": 0,
                        "comment": "BoletaManual",
                        "type_time": mt5.ORDER_TIME_GTC,
                        "type_filling": fill,
                    }
                    res = mt5.order_send(req)
                    if res is not None and int(getattr(res, "retcode", -1)) in (
                        mt5.TRADE_RETCODE_DONE,
                        mt5.TRADE_RETCODE_DONE_PARTIAL,
                    ):
                        px_real = float(getattr(res, "price", px_exec) or px_exec)
                        ticket_real = int(getattr(res, "order", 0) or getattr(res, "deal", 0) or 0)
                        logger.info(
                            "BOLETA MANUAL %s %s %g @ %.5f sl=%.5f tp=%.5f ticket=%d",
                            sym_up, lado_up, vol, px_real, sl_px, tp_px, ticket_real,
                        )
                        return {
                            "ok": True,
                            "ativo": sym_up,
                            "modo": "MERCADO",
                            "lado": lado_up,
                            "volume": vol,
                            "preco": px_real,
                            "sl": sl_px,
                            "tp": tp_px,
                            "ticket": ticket_real,
                        }
                    msg = getattr(res, "comment", None) if res is not None else str(mt5.last_error())
                    ret = int(getattr(res, "retcode", -1)) if res is not None else -1
                    ultimo_erro = f"{msg} (retcode={ret})"
                    if ret in (10004, 10020, 10021):  # REQUOTE / PRICE_CHANGED / PRICE_OFF
                        requote = True
                        break
                    if ret not in (10030,):
                        break
                if not requote:
                    break
            return {"ok": False, "erro": ultimo_erro}
        finally:
            if inicializou_agora:
                mt5.shutdown()

    @staticmethod
    @_com_lock_mt5
    def _zerar_manual_ativo_mt5_sync(ativo: str) -> Dict[str, Any]:
        """Fecha somente posicoes MANUAL (magic=0) do ativo no MT5 (100% DEMO)."""
        sym_up = (ativo or "").strip().upper()
        if not sym_up:
            return {"ok": False, "erro": "Ativo obrigatorio"}
        try:
            import MetaTrader5 as mt5
        except ImportError:
            return {"ok": False, "erro": "Biblioteca MetaTrader5 indisponivel"}

        inicializou_agora = False
        if mt5.terminal_info() is None or mt5.account_info() is None:
            mt5_path = ExecutorSimulado._resolver_terminal_mt5()
            ok_init = mt5.initialize(path=mt5_path) if mt5_path else mt5.initialize()
            if not ok_init:
                return {"ok": False, "erro": f"MT5 initialize falhou: {mt5.last_error()}"}
            inicializou_agora = True
        try:
            conta = mt5.account_info()
            if conta is None:
                return {"ok": False, "erro": "Conta MT5 indisponivel"}
            if int(getattr(conta, "trade_mode", 2)) == 2:
                return {"ok": False, "erro": "BLOQUEADO: conta REAL"}
            conta_demo = os.getenv("EXECUTOR_CONTA_DEMO", "").strip()
            if conta_demo and str(conta.login) != conta_demo:
                return {"ok": False, "erro": f"BLOQUEADO: conta {conta.login} != DEMO {conta_demo}"}

            posicoes = [
                p for p in (mt5.positions_get(symbol=sym_up) or [])
                if int(getattr(p, "magic", -1)) == 0
                and "giro" not in str(getattr(p, "comment", "") or "").lower()
                and "pontemacb3" not in str(getattr(p, "comment", "") or "").lower()
            ]
            if not posicoes:
                return {"ok": True, "ativo": sym_up, "fechadas": 0, "msg": "Sem posicoes manuais abertas"}

            info = mt5.symbol_info(sym_up)
            fillings = ExecutorSimulado._fillings_mt5(mt5, info)
            fechadas = 0
            erros: List[str] = []
            tickets_fechados: List[int] = []
            for p in posicoes:
                tk = mt5.symbol_info_tick(str(p.symbol))
                if tk is None:
                    erros.append(f"#{p.ticket}: sem cotacao")
                    continue
                eh_compra = int(p.type) == 0
                px = float(tk.bid if eh_compra else tk.ask)
                tp_fech = mt5.ORDER_TYPE_SELL if eh_compra else mt5.ORDER_TYPE_BUY
                ok_p = False
                ult_e = ""
                for fill in fillings:
                    req = {
                        "action": mt5.TRADE_ACTION_DEAL,
                        "position": int(p.ticket),
                        "symbol": str(p.symbol),
                        "volume": float(p.volume),
                        "type": tp_fech,
                        "price": px,
                        "deviation": 30,
                        "magic": 0,
                        "comment": "BoletaZerar",
                        "type_time": mt5.ORDER_TIME_GTC,
                        "type_filling": fill,
                    }
                    res = mt5.order_send(req)
                    if res is not None and int(getattr(res, "retcode", -1)) in (
                        mt5.TRADE_RETCODE_DONE,
                        mt5.TRADE_RETCODE_DONE_PARTIAL,
                    ):
                        fechadas += 1
                        tickets_fechados.append(int(p.ticket))
                        ok_p = True
                        break
                    ult_e = getattr(res, "comment", None) if res is not None else str(mt5.last_error())
                    if int(getattr(res, "retcode", -1) if res else -1) not in (10030,):
                        break
                if not ok_p:
                    erros.append(f"#{p.ticket}: {ult_e}")
            logger.info("BOLETA ZERAR MANUAL %s: %d/%d fechada(s)", sym_up, fechadas, len(posicoes))
            return {
                "ok": fechadas > 0 or not erros,
                "ativo": sym_up,
                "fechadas": fechadas,
                "tickets": tickets_fechados,
                "erro": "; ".join(erros) if erros else None,
            }
        finally:
            if inicializou_agora:
                mt5.shutdown()

    @staticmethod
    @_com_lock_mt5
    def _inverter_manual_ativo_mt5_sync(ativo: str, volume_padrao: float = 0.0) -> Dict[str, Any]:
        """Inverte a posicao liquida MANUAL (magic=0) do ativo no MT5 (100% DEMO)."""
        sym_up = (ativo or "").strip().upper()
        if not sym_up:
            return {"ok": False, "erro": "Ativo obrigatorio"}
        try:
            import MetaTrader5 as mt5
        except ImportError:
            return {"ok": False, "erro": "Biblioteca MetaTrader5 indisponivel"}

        inicializou_agora = False
        if mt5.terminal_info() is None or mt5.account_info() is None:
            mt5_path = ExecutorSimulado._resolver_terminal_mt5()
            ok_init = mt5.initialize(path=mt5_path) if mt5_path else mt5.initialize()
            if not ok_init:
                return {"ok": False, "erro": f"MT5 initialize falhou: {mt5.last_error()}"}
            inicializou_agora = True
        try:
            conta = mt5.account_info()
            if conta is None:
                return {"ok": False, "erro": "Conta MT5 indisponivel"}
            if int(getattr(conta, "trade_mode", 2)) == 2:
                return {"ok": False, "erro": "BLOQUEADO: conta REAL"}
            conta_demo = os.getenv("EXECUTOR_CONTA_DEMO", "").strip()
            if conta_demo and str(conta.login) != conta_demo:
                return {"ok": False, "erro": f"BLOQUEADO: conta {conta.login} != DEMO {conta_demo}"}

            posicoes = [
                p for p in (mt5.positions_get(symbol=sym_up) or [])
                if int(getattr(p, "magic", -1)) == 0
                and "giro" not in str(getattr(p, "comment", "") or "").lower()
                and "pontemacb3" not in str(getattr(p, "comment", "") or "").lower()
            ]
            net_vol = 0.0
            for p in posicoes:
                net_vol += float(p.volume) if int(p.type) == 0 else -float(p.volume)
        finally:
            if inicializou_agora:
                mt5.shutdown()

        if not posicoes or abs(net_vol) <= 1e-9:
            return {"ok": False, "erro": "Sem posicao manual liquida para inverter"}

        lado_novo = "VENDA" if net_vol > 0 else "COMPRA"
        vol_novo = abs(net_vol) if abs(net_vol) > 0 else float(volume_padrao or 0.0)
        res_z = ExecutorSimulado._zerar_manual_ativo_mt5_sync(sym_up)
        if not res_z.get("ok"):
            return res_z
        res_a = ExecutorSimulado._enviar_ordem_manual_mt5_sync(sym_up, lado_novo, vol_novo, modo="MERCADO")
        if not res_a.get("ok"):
            return {"ok": False, "erro": f"Zerou {res_z.get('fechadas')}, mas falhou ao abrir {lado_novo}: {res_a.get('erro')}"}
        return {
            "ok": True,
            "ativo": sym_up,
            "fechadas": res_z.get("fechadas", 0),
            "lado": lado_novo,
            "volume": res_a.get("volume"),
            "preco": res_a.get("preco"),
            "ticket": res_a.get("ticket"),
        }

    @staticmethod
    def _cancelar_todas_pendentes_mt5_sync() -> Dict[str, Any]:
        """Cancela as pendentes manuais de todos os ativos da conta (panico, 100% DEMO)."""
        return ExecutorSimulado._cancelar_pendentes_manual_mt5_sync("", todas=True)

    @staticmethod
    @_com_lock_mt5
    def _cancelar_pendentes_manual_mt5_sync(ativo: str, ticket: int = 0, todas: bool = False) -> Dict[str, Any]:
        """Cancela ordens pendentes MANUAL (magic=0) do ativo ou por ticket (100% DEMO)."""
        sym_up = (ativo or "").strip().upper()
        try:
            import MetaTrader5 as mt5
        except ImportError:
            return {"ok": False, "erro": "Biblioteca MetaTrader5 indisponivel"}

        inicializou_agora = False
        if mt5.terminal_info() is None or mt5.account_info() is None:
            mt5_path = ExecutorSimulado._resolver_terminal_mt5()
            ok_init = mt5.initialize(path=mt5_path) if mt5_path else mt5.initialize()
            if not ok_init:
                return {"ok": False, "erro": f"MT5 initialize falhou: {mt5.last_error()}"}
            inicializou_agora = True
        try:
            conta = mt5.account_info()
            if conta is None:
                return {"ok": False, "erro": "Conta MT5 indisponivel"}
            if int(getattr(conta, "trade_mode", 2)) == 2:
                return {"ok": False, "erro": "BLOQUEADO: conta REAL"}
            conta_demo = os.getenv("EXECUTOR_CONTA_DEMO", "").strip()
            if conta_demo and str(conta.login) != conta_demo:
                return {"ok": False, "erro": f"BLOQUEADO: conta {conta.login} != DEMO {conta_demo}"}

            if todas:
                ordens = [o for o in (mt5.orders_get() or []) if int(getattr(o, "magic", -1)) == 0]
            elif ticket > 0:
                ordens = [o for o in (mt5.orders_get(ticket=int(ticket)) or []) if int(getattr(o, "magic", -1)) == 0]
            else:
                ordens = [o for o in (mt5.orders_get(symbol=sym_up) or []) if int(getattr(o, "magic", -1)) == 0]
            if not ordens:
                return {"ok": True, "ativo": sym_up, "canceladas": 0, "msg": "Sem ordens pendentes manuais"}

            canceladas = 0
            erros: List[str] = []
            for o in ordens:
                res = mt5.order_send({"action": mt5.TRADE_ACTION_REMOVE, "order": int(o.ticket)})
                if res is not None and int(getattr(res, "retcode", -1)) == mt5.TRADE_RETCODE_DONE:
                    canceladas += 1
                else:
                    msg = getattr(res, "comment", None) if res is not None else str(mt5.last_error())
                    erros.append(f"#{o.ticket}: {msg}")
            logger.info("BOLETA CANCELAR PEND %s: %d/%d", sym_up or f"#{ticket}", canceladas, len(ordens))
            return {"ok": canceladas > 0 or not erros, "ativo": sym_up, "canceladas": canceladas, "erro": "; ".join(erros) if erros else None}
        finally:
            if inicializou_agora:
                mt5.shutdown()

    async def _reconciliar_posicoes_executor(self, dados: Dict[str, Any], agora: float) -> None:
        """Adota posicoes reais do MT5 sem posicao simulada e sincroniza ticket/preco/lote."""
        posicoes = dados.get("posicoes") or []
        if not isinstance(posicoes, list):
            return
        # Remove da trava tickets que ja sairam do MT5 (ou expiraram apos 300s).
        if self._tickets_fechados_pendentes:
            abertos_tickets = {int(px.get("ticket") or 0) for px in posicoes if isinstance(px, dict)}
            for tk_f, ts_f in list(self._tickets_fechados_pendentes.items()):
                if tk_f not in abertos_tickets or (agora - ts_f) >= 300.0:
                    self._tickets_fechados_pendentes.pop(tk_f, None)
        offset_srv = float(dados.get("offset_servidor_s") or 0.0)
        tickets_manuais_ativos: "set[int]" = set()
        mudou_manuais = False
        seg_map_man = await self._ler_seguranca_usd() if PARCIAIS_MANUAIS_ATIVO else {}
        for p in posicoes:
            if not isinstance(p, dict):
                continue
            sym = str(p.get("ativo") or p.get("simbolo") or "").strip().upper()
            if not sym:
                continue
            lado = str(p.get("lado") or "").strip().upper()
            origem_real = str(p.get("origem") or "").strip().upper()
            if lado not in {"COMPRA", "VENDA"}:
                continue
            if origem_real == "MANUAL" and PARCIAIS_MANUAIS_ATIVO:
                tk_man = int(p.get("ticket") or 0)
                lote_man = float(p.get("lote") or 0.0)
                px_man = float(p.get("preco_entrada") or 0.0)
                _, min_lote_man = self._passo_e_min_lote(sym)
                if tk_man > 0 and px_man > 0 and lote_man >= (min_lote_man * 2.0 - 1e-9):
                    tickets_manuais_ativos.add(tk_man)
                    if tk_man not in self._parciais_manuais:
                        seg_man = self._seguranca_usd_do_ativo(seg_map_man, sym)
                        pos_tmp = PosicaoSimulada(
                            ativo=sym, lado=lado, preco_entrada=px_man, stop=0.0, alvo=0.0,
                            aberto_em="", aberto_monotonic=0.0, delta=0.0, imbalance=0.0,
                            regime=None, preco_ultimo=px_man, lote=lote_man, lote_inicial=lote_man, ticket=tk_man,
                        )
                        be_m = float(seg_man.get("break_even_usd") or 0.0)
                        ts_m = float(seg_man.get("trailing_gatilho_usd") or 0.0)
                        px_p1 = self._preco_para_lucro_usd(pos_tmp, be_m, lote_man) if be_m > 0 else None
                        px_p2 = self._preco_para_lucro_usd(pos_tmp, ts_m, lote_man) if ts_m > 0 else None
                        self._parciais_manuais[tk_man] = {
                            "ticket": tk_man,
                            "ativo": sym,
                            "lado": lado,
                            "preco_entrada": px_man,
                            "lote_inicial": lote_man,
                            "lote_atual": lote_man,
                            "parcial_p1_feita": False,
                            "parcial_p2_feita": False,
                            "parcial_p1_preco": round(float(px_p1), 6) if px_p1 and px_p1 > 0 else 0.0,
                            "parcial_p2_preco": round(float(px_p2), 6) if px_p2 and px_p2 > 0 else 0.0,
                        }
                        mudou_manuais = True
                    else:
                        st_m = self._parciais_manuais[tk_man]
                        if abs(float(st_m.get("lote_atual") or 0.0) - lote_man) > 1e-9:
                            st_m["lote_atual"] = lote_man
                            mudou_manuais = True
            if origem_real not in {"MACD", "TELEMETRIA"}:
                continue
            if not ENVIAR_MT5:
                continue
            if ATIVOS and sym not in ATIVOS:
                continue
            # Sincroniza simulada casada.
            sim = self.abertas.get(sym)
            if sim is not None:
                if sim.lado != lado:
                    continue
                alterou = False
                ticket_real = int(p.get("ticket") or 0)
                if ticket_real > 0 and sim.ticket != ticket_real:
                    sim.ticket = ticket_real
                    alterou = True
                preco_real = float(p.get("preco_entrada") or 0.0)
                if preco_real > 0.0 and abs(preco_real - sim.preco_entrada) > 1e-9:
                    sim.preco_entrada = preco_real
                    alterou = True
                lote_real = float(p.get("lote") or 0.0)
                if lote_real > 0.0 and (sim.lote is None or abs(lote_real - (sim.lote or 0.0)) > 1e-9):
                    sim.lote = lote_real
                    alterou = True
                if alterou:
                    logger.info("RECONCILIACAO EXECUTOR MT5: %s %s sincronizada com #%s", sym, lado, ticket_real or sim.ticket or "-")
                    await self._salvar_abertas()
                continue
            # Adota posicao real sem simulada (somente fora da janela de confirmacao e sem fechamento pendente).
            if self._ordem_futuro is not None:
                continue
            if (agora - self._ultima_tentativa_ordem) < 6.0:
                continue
            ticket_cand = int(p.get("ticket") or 0)
            if ticket_cand > 0 and ticket_cand in self._tickets_fechados_pendentes:
                if self._deve_logar(sym, "reconciliar_ticket_fechado"):
                    logger.info(
                        "RECONCILIACAO EXECUTOR MT5: ignorando %s #%d (fechamento ja enviado, aguardando MT5)",
                        sym, ticket_cand,
                    )
                continue
            if (agora - self._fechamento_recente.get(sym, -1e9)) < 30.0:
                continue
            preco = float(p.get("preco_entrada") or 0.0)
            if preco <= 0.0:
                continue
            aberto_ts = float(p.get("aberto_em") or 0.0)
            aberto_utc = aberto_ts - offset_srv if aberto_ts > 0.0 else 0.0
            idade = max(0.0, time.time() - aberto_utc) if aberto_utc > 0.0 else 0.0
            aberto_em = datetime.fromtimestamp(aberto_utc, timezone.utc).isoformat() if aberto_utc > 0.0 else _agora().isoformat()
            preco_atual = float(p.get("preco_atual") or preco)
            lote_real = float(p.get("lote") or 0.0)
            stop_real = float(p.get("stop") or 0.0)
            stop_no_lucro = stop_real > 0.0 and (
                (lado == "COMPRA" and stop_real >= preco)
                or (lado == "VENDA" and stop_real <= preco)
            )
            pos_adotada = PosicaoSimulada(
                ativo=sym,
                lado=lado,
                preco_entrada=preco,
                stop=stop_real,
                alvo=float(p.get("alvo") or 0.0),
                aberto_em=aberto_em,
                aberto_monotonic=agora - idade,
                delta=0.0,
                imbalance=0.0,
                regime=None,
                preco_ultimo=preco_atual,
                melhor_preco=preco_atual,
                pior_preco=preco_atual,
                origem="MACD_ZERO" if (origem_real == "MACD" and sym in MACD_ZERO_ATIVOS) else "ABSORCAO",
                lote=lote_real if lote_real > 0 else None,
                ticket=ticket_cand or None,
                breakeven_ativo=stop_no_lucro,
            )
            self.abertas[sym] = pos_adotada
            self.ultima_entrada[sym] = pos_adotada.aberto_monotonic
            logger.info("RECONCILIACAO EXECUTOR MT5: posicao real %s %s #%s adotada (origem=%s entrada=%.2f)", sym, lado, pos_adotada.ticket or "-", origem_real, preco)
            await self._salvar_abertas()
        for tk_old in list(self._parciais_manuais.keys()):
            if tk_old not in tickets_manuais_ativos:
                self._parciais_manuais.pop(tk_old, None)
                self._parciais_manuais_locks.pop(tk_old, None)
                mudou_manuais = True
        if mudou_manuais:
            await self._salvar_parciais_manuais()

    @staticmethod
    def _ler_velas_m1_mt5_sync(
        ativos: List[str], qtd: int = 500, offset_srv_s: int = 0
    ) -> Dict[str, List[Dict[str, Any]]]:
        """Puxa candles M1 recentes direto do MT5 (util quando o mercado esta fechado)."""
        if not ativos:
            return {}
        try:
            import MetaTrader5 as mt5
        except ImportError:
            return {}
        inicializou_agora = False
        if mt5.terminal_info() is None or mt5.account_info() is None:
            mt5_path = ExecutorSimulado._resolver_terminal_mt5()
            ok_init = mt5.initialize(path=mt5_path) if mt5_path else mt5.initialize()
            if not ok_init:
                return {}
            inicializou_agora = True
        saida: Dict[str, List[Dict[str, Any]]] = {}
        try:
            for sym in ativos:
                sym_up = str(sym or "").strip().upper()
                if not sym_up:
                    continue
                try:
                    mt5.symbol_select(sym_up, True)
                    rates = mt5.copy_rates_from_pos(sym_up, mt5.TIMEFRAME_M1, 0, int(qtd))
                    if rates is None or len(rates) == 0:
                        continue
                    velas: List[Dict[str, Any]] = []
                    for bar in rates:
                        ts = int(bar["time"]) - int(offset_srv_s)
                        c = float(bar["close"])
                        if ts > 0 and c > 0:
                            vol = float(bar["real_volume"] or bar["tick_volume"] or 1.0)
                            velas.append({
                                "t": ts,
                                "o": float(bar["open"]),
                                "h": float(bar["high"]),
                                "l": float(bar["low"]),
                                "c": c,
                                "v": max(1.0, vol),
                            })
                    if velas:
                        saida[sym_up] = velas
                except Exception:
                    continue
            return saida
        finally:
            if inicializou_agora:
                mt5.shutdown()

    async def monitorar_mt5(self) -> None:

        """Publica no Redis as posicoes reais do MT5 a cada 2 s e reconcilia Giro a cada 10 s."""

        ultimo_log = 0.0

        ultimo_sync_giro = 0.0

        ultimo_sync_velas = 0.0

        demo_autorizada = os.getenv("EXECUTOR_CONTA_DEMO", "").strip()

        while True:

            try:

                dados = await asyncio.to_thread(self._ler_mt5)

                if dados is None:

                    agora = asyncio.get_running_loop().time()

                    if agora - ultimo_log > 60.0:

                        ultimo_log = agora

                        logger.warning(

                            "nao consegui ler posicoes do MT5 (terminal fechado ou MetaTrader5 ausente)"

                        )

                else:

                    await self.redis.set(CHAVE_MT5_POSICOES, json.dumps(dados))

                    agora = asyncio.get_running_loop().time()

                    await self._verificar_virada_dia()

                    await self._verificar_fechamento_b3_diario(dados)

                    if self._ultimo_hist_dia_ts == 0.0 or (agora - self._ultimo_hist_dia_ts) >= 30.0:

                        self._ultimo_hist_dia_ts = agora

                        await asyncio.to_thread(self._salvar_historico_diario_sync, dados)

                    if ultimo_sync_velas == 0.0 or (agora - ultimo_sync_velas) >= 300.0:

                        ultimo_sync_velas = agora

                        try:

                            ativos_v = sorted(
                                {str(a).strip().upper() for a in (self.giro.ativos_permitidos or []) if a}
                                | {str(a).strip().upper() for a in self.giro.ativos.keys() if a}
                            )

                            if ativos_v:

                                offset_srv = int(dados.get("offset_servidor_s") or 0)

                                agora_utc = time.time()

                                pv = self.redis.pipeline()

                                for sym_v in ativos_v:

                                    pv.get(f"b3:historico:velas1m:{sym_v}")

                                atuais_v = await pv.execute()

                                pendentes_v: List[str] = []

                                mapa_atuais: Dict[str, List[Dict[str, Any]]] = {}

                                for sym_v, bruto_v in zip(ativos_v, atuais_v):

                                    lst_v: List[Dict[str, Any]] = []

                                    if bruto_v:

                                        try:

                                            dec_v = json.loads(bruto_v)

                                            if isinstance(dec_v, list):

                                                lst_v = dec_v

                                        except Exception:

                                            pass

                                    mapa_atuais[sym_v] = lst_v

                                    ult_t = int(lst_v[-1].get("t") or 0) if lst_v else 0

                                    if (not lst_v) or (agora_utc - ult_t > 180.0):

                                        pendentes_v.append(sym_v)

                                if pendentes_v:

                                    novas_v = await asyncio.to_thread(

                                        self._ler_velas_m1_mt5_sync, pendentes_v, 500, offset_srv

                                    )

                                    if novas_v:

                                        ps = self.redis.pipeline()

                                        for sym_v, lst_novas in novas_v.items():

                                            por_t: Dict[int, Dict[str, Any]] = {}

                                            for item_v in mapa_atuais.get(sym_v, []):

                                                if isinstance(item_v, dict) and item_v.get("t"):

                                                    por_t[int(item_v["t"])] = item_v

                                            for item_v in lst_novas:

                                                por_t[int(item_v["t"])] = item_v

                                            merged = [por_t[k] for k in sorted(por_t.keys())][-2000:]

                                            ps.set(f"b3:historico:velas1m:{sym_v}", json.dumps(merged))

                                        await ps.execute()

                                        logger.info("VELAS M1 MT5 sincronizadas para: %s", ",".join(sorted(novas_v.keys())))

                        except Exception as exc_v:

                            logger.warning("falha ao sincronizar velas M1 do MT5: %s", exc_v)

                    conta_mt5 = str(dados.get("conta") or "").strip()

                    conta_ok = (not demo_autorizada) or (conta_mt5 == demo_autorizada)

                    if (

                        ENVIAR_MT5

                        and self.giro.ativo

                        and self.giro.modo == "hedge_b3"

                        and conta_ok

                        and (ultimo_sync_giro == 0.0 or (agora - ultimo_sync_giro) >= 2.0)

                    ):

                        ultimo_sync_giro = agora

                        pos_mt5_lista = dados.get("posicoes") or []

                        reconciliados = self.giro.reconciliar_mt5(pos_mt5_lista)

                        pendentes_tp = self.giro.alvos_pm_desalinhados(
                            pos_mt5_lista, tickets_ignorados=self._tickets_sltp_manual
                        )

                        if reconciliados:

                            await self._salvar_giro()

                            logger.info("RECONCILIACAO GIRO MT5: %s", ", ".join(reconciliados))

                        if pendentes_tp:

                            for sym_tp, lado_tp, val_tp in pendentes_tp:

                                await asyncio.to_thread(
                                    self._atualizar_tp_giro_mt5_sync, sym_tp, lado_tp, val_tp, self._tickets_sltp_manual
                                )

                            await self._salvar_giro()

                    # Reconcilia posicoes de Telemetria encerradas diretamente no MT5 (limpa linhas/parciais da tela)
                    if ENVIAR_MT5 and conta_ok and self.abertas:
                        pos_mt5_tele = {
                            (
                                str(p.get("simbolo") or p.get("ativo") or "").strip().upper(),
                                str(p.get("lado") or "").strip().upper(),
                            )
                            for p in (dados.get("posicoes") or [])
                            if str(p.get("origem") or "").strip().upper() in {"TELEMETRIA", "MACD"}
                        }
                        for sym_ab, pos_ab in list(self.abertas.items()):
                            if sym_ab in ATIVOS_SEM_MT5:
                                continue
                            if (agora - pos_ab.aberto_monotonic) < 8.0:
                                continue
                            if (sym_ab, pos_ab.lado) not in pos_mt5_tele:
                                px_f = pos_ab.preco_ultimo or pos_ab.preco_entrada
                                pnl_f = pos_ab.pnl_bps(px_f)
                                res_f = "ACERTO" if pnl_f > 0 else ("ERRO" if pnl_f < 0 else "EXPIRADO")
                                logger.info(
                                    "RECONCILIACAO TELEMETRIA MT5: %s %s ja encerrada no MT5; limpando estado interno",
                                    sym_ab, pos_ab.lado,
                                )
                                await self._fechar(pos_ab, res_f, px_f, "mt5_fechada")

                    # Limpa da trava manual tickets que ja foram encerrados no MT5
                    if self._tickets_sltp_manual:
                        abertos_set = {int(p.get("ticket") or 0) for p in (dados.get("posicoes") or [])}
                        antes_manual = set(self._tickets_sltp_manual)
                        self._tickets_sltp_manual.intersection_update(abertos_set)
                        if self._tickets_sltp_manual != antes_manual:
                            await self._salvar_tickets_sltp_manual()

                    # Reconcilia parciais manuais (mesmo se ENVIAR_MT5=0) e posicoes reais sem simulada (ENVIAR_MT5=1).
                    if conta_ok:
                        await self._reconciliar_posicoes_executor(dados, agora)
                        await self._processar_parciais_manuais_mt5(dados)

            except Exception as exc:

                agora = asyncio.get_running_loop().time()

                if agora - ultimo_log > 60.0:

                    ultimo_log = agora

                    logger.warning("falha ao monitorar MT5: %s", exc)

            await asyncio.sleep(INTERVALO_MT5_S)

    # -------------------------------------------------------------------- canal

    async def escutar_comandos(self) -> None:

        """Controle do operador: PLAY/PAUSE e ZERAR por ativo."""

        pubsub = self.redis.pubsub()

        await pubsub.subscribe(CANAL_COMANDOS)

        logger.info("escutando comandos em %s", CANAL_COMANDOS)

        async for mensagem in pubsub.listen():

            if mensagem.get("type") != "message":

                continue

            payload = self._decodificar(mensagem.get("data"))

            if not isinstance(payload, dict):

                continue

            acao = str(payload.get("acao") or "").upper()

            ativo = str(payload.get("ativo") or "").strip().upper()

            if acao == "CONTROLE_ATIVO" and ativo:

                controle = str(payload.get("controle") or "").upper()

                if controle == "PAUSE":

                    self.pausados.add(ativo)

                    logger.info("ativo %s PAUSADO pelo operador", ativo)

                elif controle == "PLAY":

                    self.pausados.discard(ativo)

                    logger.info("ativo %s LIBERADO (PLAY) pelo operador", ativo)

            elif acao == "ZERAR_E_BLOQUEAR":

                req_id = str(payload.get("req_id") or "")
                try:
                    res_pan = await self._panico()
                except Exception as exc:
                    logger.exception("falha no panico")
                    res_pan = {"ok": False, "bloqueado": self.bloqueado, "restantes": None, "erros": [str(exc)]}
                if req_id:
                    chave_resp = f"b3:cmd:resp_list:{req_id}"
                    await self.redis.rpush(chave_resp, json.dumps(res_pan))
                    await self.redis.expire(chave_resp, 60)

            elif acao == "DESBLOQUEAR":

                self.bloqueado = False
                logger.warning("DESBLOQUEAR: novas entradas liberadas pelo operador")

            elif self.bloqueado and acao in {"ORDEM_MANUAL_MT5", "INVERTER_MANUAL_MT5"}:

                req_id = str(payload.get("req_id") or "")
                if req_id:
                    recusa = {"ok": False, "erro": "BLOQUEADO pelo panico: libere as entradas antes de operar"}
                    await self.redis.set(f"b3:cmd:resp:{req_id}", json.dumps(recusa), ex=20)

            elif acao == "ZERAR_ATIVO" and ativo:

                await self._zerar_ativo(ativo)

            elif acao == "ATUALIZAR_RENKO" and ativo:

                try:

                    brick = float(payload.get("brick_size") or 0.0)

                except (TypeError, ValueError):

                    brick = 0.0

                if brick > 0 and self.giro.definir_bloco(ativo, brick):

                    # Atualiza a base manual protegida para o Auto-Calibrador nunca reverter para valor velho
                    self._autocal_brick_base[ativo] = brick
                    logger.info("bloco Renko atualizado pelo operador ativo=%s brick=%g", ativo, brick)

                    if self.giro.ativo:

                        await self._salvar_giro()

            elif acao == "REINICIAR_EXECUTOR":

                self._config = {}

                self._config_ts = 0.0

                logger.info("REINICIAR_EXECUTOR: configuracao recarregada")

            elif acao == "MODIFICAR_SLTP_TICKET":

                req_id = str(payload.get("req_id") or "")
                try:
                    ticket_alvo = int(payload.get("ticket") or 0)
                except (TypeError, ValueError):
                    ticket_alvo = 0
                sl_val = payload.get("sl")
                tp_val = payload.get("tp")
                res_mod = await asyncio.to_thread(
                    self._modificar_sltp_ticket_mt5_sync,
                    ticket_alvo,
                    float(sl_val) if sl_val is not None else None,
                    float(tp_val) if tp_val is not None else None,
                )
                if res_mod.get("ok") and ticket_alvo > 0:
                    self._tickets_sltp_manual.add(ticket_alvo)
                    await self._salvar_tickets_sltp_manual()
                    dados_now = await asyncio.to_thread(self._ler_mt5)
                    if dados_now is not None:
                        await self.redis.set(CHAVE_MT5_POSICOES, json.dumps(dados_now))
                if req_id:
                    await self.redis.set(f"b3:cmd:resp:{req_id}", json.dumps(res_mod), ex=20)

            elif acao == "FECHAR_TICKET_MT5":

                req_id = str(payload.get("req_id") or "")
                try:
                    ticket_alvo = int(payload.get("ticket") or 0)
                except (TypeError, ValueError):
                    ticket_alvo = 0
                res_fech = await asyncio.to_thread(self._fechar_ticket_mt5_sync, ticket_alvo)
                if res_fech.get("ok"):
                    if ticket_alvo in self._tickets_sltp_manual:
                        self._tickets_sltp_manual.discard(ticket_alvo)
                        await self._salvar_tickets_sltp_manual()
                    # Se o ticket fechado pertencia a Telemetria (nao Giro nem Manual), limpa tambem o espelho interno
                    sym_fech = str(res_fech.get("ativo") or "").strip().upper()
                    if sym_fech and bool(res_fech.get("eh_telemetria")) and sym_fech in self.abertas:
                        pos_tel = self.abertas.get(sym_fech)
                        if pos_tel is not None:
                            px_tel = float(res_fech.get("preco") or pos_tel.preco_ultimo or pos_tel.preco_entrada)
                            pnl_tel = pos_tel.pnl_bps(px_tel)
                            res_tel = "ACERTO" if pnl_tel > 0 else ("ERRO" if pnl_tel < 0 else "EXPIRADO")
                            await self._fechar(pos_tel, res_tel, px_tel, "zerar_operador", aplicar_slippage=False)
                    dados_now = await asyncio.to_thread(self._ler_mt5)
                    if dados_now is not None:
                        await self.redis.set(CHAVE_MT5_POSICOES, json.dumps(dados_now))
                if req_id:
                    await self.redis.set(f"b3:cmd:resp:{req_id}", json.dumps(res_fech), ex=20)

            elif acao == "FECHAR_TELEMETRIA":

                req_id = str(payload.get("req_id") or "")
                res_tel = await self._fechar_telemetria(ativo)
                if res_tel.get("ok"):
                    dados_now = await asyncio.to_thread(self._ler_mt5)
                    if dados_now is not None:
                        await self.redis.set(CHAVE_MT5_POSICOES, json.dumps(dados_now))
                if req_id:
                    await self.redis.set(f"b3:cmd:resp:{req_id}", json.dumps(res_tel), ex=20)

            elif acao == "ORDEM_MANUAL_MT5":

                req_id = str(payload.get("req_id") or "")
                res_man = await asyncio.to_thread(
                    self._enviar_ordem_manual_mt5_sync,
                    ativo,
                    str(payload.get("lado") or ""),
                    float(payload.get("volume") or 0.0),
                    str(payload.get("modo") or "MERCADO"),
                    float(payload.get("preco") or 0.0),
                    float(payload.get("sl_dist") or 0.0),
                    float(payload.get("tp_dist") or 0.0),
                )
                if req_id:
                    resp_json = json.dumps(res_man)
                    pipe_r = self.redis.pipeline()
                    pipe_r.rpush(f"b3:cmd:resp_list:{req_id}", resp_json)
                    pipe_r.expire(f"b3:cmd:resp_list:{req_id}", 20)
                    pipe_r.set(f"b3:cmd:resp:{req_id}", resp_json, ex=20)
                    await pipe_r.execute()
                if res_man.get("ok"):
                    async def _sync_pos_bg() -> None:
                        dados_now = await asyncio.to_thread(self._ler_mt5)
                        if dados_now is not None:
                            await self.redis.set(CHAVE_MT5_POSICOES, json.dumps(dados_now))
                    asyncio.create_task(_sync_pos_bg())

            elif acao == "ZERAR_MANUAL_MT5":

                req_id = str(payload.get("req_id") or "")
                res_zm = await asyncio.to_thread(self._zerar_manual_ativo_mt5_sync, ativo)
                if res_zm.get("ok"):
                    antes_zm = len(self._tickets_sltp_manual)
                    for tk_f in (res_zm.get("tickets") or []):
                        self._tickets_sltp_manual.discard(int(tk_f))
                    if len(self._tickets_sltp_manual) != antes_zm:
                        await self._salvar_tickets_sltp_manual()
                if req_id:
                    resp_json = json.dumps(res_zm)
                    pipe_r = self.redis.pipeline()
                    pipe_r.rpush(f"b3:cmd:resp_list:{req_id}", resp_json)
                    pipe_r.expire(f"b3:cmd:resp_list:{req_id}", 20)
                    pipe_r.set(f"b3:cmd:resp:{req_id}", resp_json, ex=20)
                    await pipe_r.execute()
                if res_zm.get("ok"):
                    async def _sync_zm_bg() -> None:
                        dados_now = await asyncio.to_thread(self._ler_mt5)
                        if dados_now is not None:
                            await self.redis.set(CHAVE_MT5_POSICOES, json.dumps(dados_now))
                    asyncio.create_task(_sync_zm_bg())

            elif acao == "INVERTER_MANUAL_MT5":

                req_id = str(payload.get("req_id") or "")
                res_inv = await asyncio.to_thread(
                    self._inverter_manual_ativo_mt5_sync,
                    ativo,
                    float(payload.get("volume") or 0.0),
                )
                if req_id:
                    resp_json = json.dumps(res_inv)
                    pipe_r = self.redis.pipeline()
                    pipe_r.rpush(f"b3:cmd:resp_list:{req_id}", resp_json)
                    pipe_r.expire(f"b3:cmd:resp_list:{req_id}", 20)
                    pipe_r.set(f"b3:cmd:resp:{req_id}", resp_json, ex=20)
                    await pipe_r.execute()
                if res_inv.get("ok"):
                    async def _sync_inv_bg() -> None:
                        dados_now = await asyncio.to_thread(self._ler_mt5)
                        if dados_now is not None:
                            await self.redis.set(CHAVE_MT5_POSICOES, json.dumps(dados_now))
                    asyncio.create_task(_sync_inv_bg())

            elif acao == "CANCELAR_PENDENTE_MT5":

                req_id = str(payload.get("req_id") or "")
                res_cp = await asyncio.to_thread(
                    self._cancelar_pendentes_manual_mt5_sync,
                    ativo,
                    int(payload.get("ticket") or 0),
                )
                if req_id:
                    resp_json = json.dumps(res_cp)
                    pipe_r = self.redis.pipeline()
                    pipe_r.rpush(f"b3:cmd:resp_list:{req_id}", resp_json)
                    pipe_r.expire(f"b3:cmd:resp_list:{req_id}", 20)
                    pipe_r.set(f"b3:cmd:resp:{req_id}", resp_json, ex=20)
                    await pipe_r.execute()
                if res_cp.get("ok"):
                    async def _sync_cp_bg() -> None:
                        dados_now = await asyncio.to_thread(self._ler_mt5)
                        if dados_now is not None:
                            await self.redis.set(CHAVE_MT5_POSICOES, json.dumps(dados_now))
                    asyncio.create_task(_sync_cp_bg())

    async def monitorar_autocalibrador(self) -> None:
        """Avalia periodicamente a frequencia por ativo (padrao seguro: SUGERIR)."""
        await asyncio.sleep(5.0)
        while True:
            try:
                pipe = self.redis.pipeline()
                pipe.get(CHAVE_AUTOCAL_CONFIG)
                pipe.hgetall(CHAVE_CONFIG_RENKO)
                pipe.hgetall("b3:estado:telemetria")
                cfg_raw, renko_raw, tele_raw = await pipe.execute()

                if cfg_raw:
                    try:
                        cfg_dec = json.loads(cfg_raw)
                        if isinstance(cfg_dec, dict):
                            self.auto_calibrador.atualizar_config(cfg_dec)
                    except Exception:
                        pass

                renko_map: Dict[str, float] = {}
                for k, v in (renko_raw or {}).items():
                    try:
                        fv = float(v)
                        if fv > 0:
                            renko_map[str(k).strip().upper()] = fv
                    except (TypeError, ValueError):
                        pass

                tele_map: Dict[str, Dict[str, Any]] = {}
                for k, v in (tele_raw or {}).items():
                    try:
                        dec = json.loads(v)
                        if isinstance(dec, dict):
                            tele_map[str(k).strip().upper()] = dec
                    except Exception:
                        pass

                ativos_set = set(tele_map.keys()) | set(self.giro.ativos.keys())
                if self.giro.ativos_permitidos:
                    ativos_set |= {str(a).strip().upper() for a in self.giro.ativos_permitidos if a}
                ativos_ord = sorted(a for a in ativos_set if a)

                velas_map: Dict[str, List[Dict[str, Any]]] = {}
                if ativos_ord:
                    pv = self.redis.pipeline()
                    for sym in ativos_ord:
                        pv.get(f"b3:historico:velas1m:{sym}")
                    res_v = await pv.execute()
                    for sym, bruto_v in zip(ativos_ord, res_v, strict=False):
                        if bruto_v:
                            try:
                                dec_v = json.loads(bruto_v)
                                if isinstance(dec_v, list):
                                    velas_map[sym] = dec_v
                            except Exception:
                                pass

                seg_map = await self._ler_seguranca_usd()
                alterou_giro = False
                for sym in ativos_ord:
                    if sym not in self._autocal_ativos_aplicados:
                        bk_env = float(self.giro.blocos_custom.get(sym) or self.giro.hedge_brick_por_ativo.get(sym) or 0.0)
                        st_g = self.giro.ativos.get(sym) or {}
                        h_g = st_g.get("hedge") if isinstance(st_g, dict) else None
                        bk_h = float(h_g.get("brick") or 0.0) if isinstance(h_g, dict) else 0.0
                        bk_pad = 0.0
                        if not renko_map.get(sym) and not bk_env and not bk_h:
                            try:
                                cfg_h = self.giro._config_hedge(sym)
                                bk_pad = float((cfg_h or {}).get("brick") or 0.0)
                            except Exception:
                                bk_pad = 0.0
                        bk_cfg = renko_map.get(sym) or bk_env or bk_h or bk_pad
                        if bk_cfg > 0:
                            self._autocal_brick_base[sym] = bk_cfg
                    elif sym in renko_map and sym not in self._autocal_brick_base:
                        self._autocal_brick_base[sym] = renko_map[sym]

                    brick_base = float(self._autocal_brick_base.get(sym) or renko_map.get(sym) or 0.0)
                    espaco_base = float(self.giro.hedge_espaco_por_ativo.get(sym) or self.giro.hedge_espaco_bricks or 2.0)

                    item_seg = seg_map.get(sym) if isinstance(seg_map, dict) else None
                    seg_base = normalizar_parametros(item_seg, ativo=sym)

                    res = self.auto_calibrador.avaliar_ativo(
                        ativo=sym,
                        velas_m1=velas_map.get(sym),
                        telemetria=tele_map.get(sym),
                        brick_base=brick_base,
                        espaco_base=espaco_base,
                        seg_base=seg_base,
                    )

                    if res.get("trocou_regime"):
                        logger.info(
                            "AUTOCAL [%s] %s -> %s (%s) | brick %g -> %g | esp %g",
                            res.get("modo"),
                            sym,
                            res.get("regime"),
                            res.get("motivo"),
                            brick_base,
                            float((res.get("sugerido") or {}).get("brick") or 0.0),
                            float((res.get("sugerido") or {}).get("espaco_bricks") or 0.0),
                        )
                        if self.auto_calibrador.historico:
                            ult = self.auto_calibrador.historico[-1]
                            try:
                                await self.redis.lpush(CHAVE_AUTOCAL_HIST, json.dumps(ult, ensure_ascii=False))
                                await self.redis.ltrim(CHAVE_AUTOCAL_HIST, 0, MAX_HISTORICO_REDIS - 1)
                            except Exception:
                                pass

                    if res.get("aplicar"):
                        ef = res.get("efetivo") or {}
                        bk_novo = float(ef.get("brick") or 0.0)
                        esp_novo = float(ef.get("espaco_bricks") or 0.0)
                        seg_novo = ef.get("seguranca")
                        self._autocal_ativos_aplicados.add(sym)
                        if bk_novo > 0:
                            bk_atual = float(self.giro.blocos_custom.get(sym) or 0.0)
                            if abs(bk_novo - bk_atual) > 1e-9:
                                self.giro.definir_bloco(sym, bk_novo)
                                alterou_giro = True
                        if esp_novo > 0:
                            self.giro.definir_espaco_dinamico(sym, esp_novo)
                        if isinstance(seg_novo, dict) and seg_novo.get("break_even_usd", 0) > 0:
                            self._autocal_seg_override[sym] = dict(seg_novo)
                        if res.get("pausar_entradas"):
                            self._autocal_pausados_extremo.add(sym)
                        else:
                            self._autocal_pausados_extremo.discard(sym)
                    else:
                        if sym in self._autocal_ativos_aplicados:
                            self._autocal_ativos_aplicados.discard(sym)
                            self._autocal_seg_override.pop(sym, None)
                            self._autocal_pausados_extremo.discard(sym)
                            self.giro.definir_espaco_dinamico(sym, None)
                            bk_rest = float(self._autocal_brick_base.get(sym) or renko_map.get(sym) or 0.0)
                            if bk_rest > 0:
                                self.giro.definir_bloco(sym, bk_rest)
                                alterou_giro = True
                            logger.info("AUTOCAL [%s] %s restaurado para base manual (brick=%g)", res.get("modo"), sym, bk_rest)

                if alterou_giro and self.giro.ativo:
                    await self._salvar_giro()

                await self.redis.set(
                    CHAVE_AUTOCAL_ESTADO,
                    json.dumps(self.auto_calibrador.serializar(), ensure_ascii=False),
                )
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.warning("autocalibrador falhou neste ciclo: %s", exc)
            await asyncio.sleep(30.0)

    async def escutar_execucoes(self) -> None:
        """Recebe os resultados de execucao MT5 publicados pela ponte.

        Usado para confirmar a ordem enviada em _abrir: se o MT5 recusar,
        a entrada nao e registrada como real nem como simulada.
        """
        pubsub = self.redis.pubsub()
        await pubsub.subscribe(CANAL_EXECUCAO)
        logger.info("escutando execucoes MT5 em %s", CANAL_EXECUCAO)
        try:
            async for mensagem in pubsub.listen():
                if mensagem.get("type") != "message":
                    continue
                payload = self._decodificar(mensagem.get("data"))
                if not isinstance(payload, dict) or payload.get("tipo") != "execucao":
                    continue
                futuro = self._ordem_futuro
                esperada = self._ordem_esperada
                if futuro is None or futuro.done() or esperada is None:
                    continue
                comando = str(payload.get("comando") or "").upper()
                if comando not in {"COMPRA", "VENDA"}:
                    continue
                try:
                    lote = round(float(payload.get("lotes") or 0.0), 2)
                except (TypeError, ValueError):
                    continue
                if (comando, lote) != esperada:
                    continue
                futuro.set_result(payload)
        finally:
            try:
                await pubsub.unsubscribe(CANAL_EXECUCAO)
            except Exception:
                pass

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

    parser.add_argument("--env-file", default="", help="arquivo .env alternativo (ex.: .env.b3)")

    argumentos = parser.parse_args()

    redis = aioredis.from_url(url_redis(), decode_responses=True)

    await redis.ping()

    _u = url_redis()
    _u_seg = f"{_u.split('://', 1)[0]}://***@{_u.split('@', 1)[1]}" if "://" in _u and "@" in _u else _u
    logger.info("Redis conectado em %s", _u_seg)

    if argumentos.resumo:

        await resumo(redis)

        await redis.aclose()

        return

    executor = ExecutorSimulado(redis)

    await executor.carregar()

    try:

        await asyncio.gather(

            executor.escutar(),

            executor.escutar_execucoes(),

            executor.varrer_timeouts(),

            executor.escutar_comandos(),

            executor.monitorar_mt5(),

            executor.monitorar_autocalibrador(),

        )

    finally:

        await redis.aclose()

if __name__ == "__main__":

    try:

        asyncio.run(main())

    except KeyboardInterrupt:

        logger.info("encerrado")

