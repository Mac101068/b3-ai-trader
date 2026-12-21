#!/usr/bin/env python3
"""Diagnostico para o operador: verifica estado do sistema e gera alertas.

Verifica condicoes relevantes do executor, giro Renko, conta MT5,
posicoes abertas e parametros. Saida curta, uma ideia por linha.
"""

import asyncio
import json
import os
import sys

sys.path.insert(0, os.path.dirname(__file__))

import redis.asyncio as aioredis
from dotenv import load_dotenv


async def main() -> None:
    load_dotenv()
    r = aioredis.from_url(os.getenv("REDIS_URL", "redis://127.0.0.1:6379/0"), decode_responses=True)

    # Config de risco
    config_bruto = await r.get("b3:config:risco") or "{}"
    try:
        configuracao = json.loads(config_bruto) if isinstance(config_bruto, str) else config_bruto
    except Exception:
        configuracao = {}

    # Controle de ativos
    controle_bruto = await r.hgetall("b3:controle:ativos") or {}
    pausados = {k.upper(): str(v).upper() for k, v in controle_bruto.items()
                if str(v).strip().upper() == "PAUSE"}

    # Estado do giro
    giro_bruto = await r.get("b3:executor:giro")
    giro_ativo = False
    if giro_bruto:
        try:
            giro_dados = json.loads(giro_bruto) if isinstance(giro_bruto, str) else giro_bruto
            giro_ativo = bool(giro_dados.get("ativo", False))
        except Exception:
            pass

    # Posicoes abertas
    abertas_bruto = await r.hgetall("b3:executor:abertas") or {}
    n_abertas = len(abertas_bruto)

    # Estatisticas
    stats_bruto = await r.hgetall("b3:executor:simulado") or {}
    acertos = float(stats_bruto.get("acertos", 0))
    erros = float(stats_bruto.get("erros", 0))
    expirados = float(stats_bruto.get("expirados", 0))

    # MT5 posicoes
    mt5_pos_bruto = await r.get("b3:mt5:posicoes") or "{}"
    try:
        mt5_pos = json.loads(mt5_pos_bruto)
    except Exception:
        mt5_pos = {}

    alerts = []

    # Verificar se executor parece estar rodando (decisoes recentes)
    decisoes_bruto = await r.lrange("b3:executor:decisoes", -1, -1)
    if not decisoes_bruto:
        alerts.append("ALERT: Nenhuma decisao registrada. O executor pode estar parado.")

    # Stop financeiro
    stop_usd = float(configuracao.get("stop_financeiro_usd") or 0)
    if stop_usd > 0 and n_abertas > 0:
        for pos in mt5_pos.get("posicoes", []):
            ativo = pos.get("ativo", "?")
            lucro_usd = float(pos.get("lucro_usd", 0) or 0)
            if abs(lucro_usd) >= stop_usd:
                alerts.append(f"ALERT: Posicao {ativo} atingiu stop financeiro USD {lucro_usd:.2f} (limite {stop_usd:.2f}).")

    if pausados:
        ativos_pau = ", ".join(sorted(pausados.keys()))
        alerts.append(f"ALERT: Ativos pausados pelo operador: {ativos_pau}.")

    if giro_ativo:
        alerts.append("INFO: Giro Renko interno ativo. Ordens limit por bloco independentes da entrada principal.")

    if n_abertas == 0:
        alerts.append("INFO: Nenhuma posicao aberta no momento.")

    if acertos + erros + expirados > 0:
        taxa = acertos / (acertos + erros + expirados) * 100.0
        alerts.append(f"STAT: Taxa de acerto {taxa:.1f}% ({acertos} acertos / {acertos+erros+expirados} encerradas).")

    # Verificar ativos autorizados
    ativos_autorizados = configuracao.get("ativos") or []
    if not ativos_autorizados:
        alerts.append("ALERT: Lista de ativos autorizados vazia na configuracao.")

    # Verificar conta demo
    conta_demo = os.getenv("EXECUTOR_CONTA_DEMO", "").strip()
    if not conta_demo:
        alerts.append("ALERT: EXECUTOR_CONTA_DEMO nao definido. Ordens reais podem ser bloqueadas.")

    if alerts:
        print("=== ALERTAS PARA OPERADOR ===")
        for a in alerts:
            print(a)
    else:
        print("Nenhum alerta em aberto. Sistema operando dentro dos parametros.")

    await r.close()


if __name__ == "__main__":
    asyncio.run(main())
