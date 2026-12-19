"""Backtest aproximado do bloqueio MACD sobre trades historicos (WING27).

Calcula o MACD de preco (EMA curta vs longa) a partir dos pontos de cada
trade e simula o bloqueio: trade cujo lado e oposto ao sinal do MACD e
marcado como "bloqueado". Compara PnL com e sem o bloqueio.

Limitacao: usa apenas preco (sem fluxo de agressao), e o MACD e calculado
a partir dos pontos do proprio trade (inicio da perna). E uma aproximacao.
"""
from __future__ import annotations

import glob
import json
import os
import sys


PASTA = os.path.join("dados", "caminhos_b3")


def macd_preco(precos: list) -> float:
    """MACD de preco: EMA8 - EMA17, em bps, usando apenas preco."""
    if len(precos) < 5:
        return 0.0
    kc = 2.0 / (8 + 1)
    kl = 2.0 / (17 + 1)
    ec = precos[0]
    el = precos[0]
    for p in precos[1:]:
        ec = p * kc + ec * (1 - kc)
        el = p * kl + el * (1 - kl)
    ultimo = precos[-1]
    if ultimo <= 0:
        return 0.0
    return (ec - el) / ultimo * 10000.0


def pnl_pts(d: dict) -> float:
    try:
        pe = float(d["preco_entrada"])
        ps = float(d["preco_saida"])
    except (KeyError, TypeError, ValueError):
        return 0.0
    lado = d.get("lado", "")
    if lado == "COMPRA":
        return ps - pe
    return pe - ps


def main() -> int:
    padrao = sys.argv[1] if len(sys.argv) > 1 else "WING27"
    pasta = sys.argv[2] if len(sys.argv) > 2 else PASTA
    arquivos = sorted(glob.glob(os.path.join(pasta, padrao + "_*.json")))
    if not arquivos:
        print("nenhum arquivo em", pasta, "para", padrao)
        return 1

    trades = []
    for a in arquivos:
        with open(a, encoding="utf-8") as f:
            d = json.load(f)
        pontos = d.get("pontos") or []
        precos = [p[1] for p in pontos if isinstance(p, list) and len(p) >= 2]
        n_ini = min(15, len(precos))
        m = macd_preco(precos[:n_ini]) if n_ini >= 5 else 0.0
        trades.append((d, m))

    total_sem = sum(pnl_pts(d) for d, _ in trades)
    n_sem = len(trades)

    bloqueados = []
    mantidos = []
    for d, m in trades:
        lado = d.get("lado", "")
        bloquear = (lado == "COMPRA" and m < 0) or (lado == "VENDA" and m > 0)
        if bloquear:
            bloqueados.append((d, m))
        else:
            mantidos.append((d, m))

    total_com = sum(pnl_pts(d) for d, _ in mantidos)
    n_com = len(mantidos)

    print("ativo:", padrao)
    print("trades totais:", n_sem)
    print("pnl total sem bloqueio: %.1f pts (%d trades)" % (total_sem, n_sem))
    print("trades bloqueados pelo MACD:", len(bloqueados))
    print("pnl total com bloqueio: %.1f pts (%d trades)" % (total_com, n_com))
    print("diferenca: %+.1f pts" % (total_com - total_sem))
    print()
    print("detalhe dos bloqueados:")
    for d, m in bloqueados[:20]:
        print("  %s %s macd=%+.2f pnl=%+.1f pts motivo=%s" % (
            str(d.get("aberto_em", ""))[:19], d.get("lado", ""), m, pnl_pts(d), d.get("motivo")
        ))
    if len(bloqueados) > 20:
        print("  ... e mais", len(bloqueados) - 20)

    def wr(lista):
        wins = sum(1 for d, _ in lista if pnl_pts(d) > 0)
        dec = len(lista)
        return wins / dec * 100 if dec else 0.0

    print()
    print("win rate sem bloqueio: %.1f%%" % wr(trades))
    print("win rate com bloqueio: %.1f%%" % wr(mantidos))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())