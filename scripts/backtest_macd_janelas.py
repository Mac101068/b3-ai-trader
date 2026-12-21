"""Backtest aproximado das janelas do MACD (12/26/9) sobre velas M1.

Compara a janela CURTA (venda confirma com 1 barra negativa) com a janela
LONGA (venda confirma com 5 barras negativas) e mostra tambem a janela atual
(3 barras). Le as velas M1 salvas pelo painel no Redis (b3:historico:velas1m:*).

Regra simulada: dentro da janela de COMPRA fica comprado (+1); dentro da janela
de VENDA fica vendido (-1). O resultado e a soma dos retornos close-to-close em
bps, sem custos. E uma aproximacao para comparar as duas janelas, nao uma
previsao de lucro.
"""
from __future__ import annotations

import json
import sys

try:
    import redis
except ImportError:  # pragma: no cover
    print("precisa do pacote redis (pip install redis)")
    raise SystemExit(1)


def macd_linha(closes: list[float]) -> list[float]:
    alpha_c = 2.0 / 13.0
    alpha_l = 2.0 / 27.0
    alpha_s = 2.0 / 10.0
    pc = 0.0
    pl = 0.0
    sc = 0.0
    linha: list[float] = []
    for i, p in enumerate(closes):
        if not (p > 0):
            linha.append(0.0)
            continue
        if i == 0 or pc == 0.0 or pl == 0.0:
            pc = p
            pl = p
            sc = 0.0
        else:
            pc = p * alpha_c + pc * (1 - alpha_c)
            pl = p * alpha_l + pl * (1 - alpha_l)
        macd_bps = (pc - pl) / p * 10000.0
        sc = macd_bps * alpha_s + sc * (1 - alpha_s)
        linha.append(macd_bps)
    return linha


def janelas(linha: list[float], confirma_venda: int) -> list[int]:
    estados: list[int] = []
    if not linha:
        return estados
    janela = -1 if linha[0] < 0 else 1
    neg_seq = confirma_venda if janela == -1 else 0
    for valor in linha:
        if janela > 0:
            if valor < 0:
                neg_seq += 1
                if neg_seq >= confirma_venda:
                    janela = -1
                    neg_seq = 0
            else:
                neg_seq = 0
        elif valor >= 0:
            janela = 1
            neg_seq = 0
        else:
            neg_seq = 0
        estados.append(janela)
    return estados


def backtest(closes: list[float], confirma_venda: int) -> dict:
    linha = macd_linha(closes)
    estados = janelas(linha, confirma_venda)
    if len(closes) < 3:
        return {"total_bps": 0.0, "trades": 0, "win_rate": 0.0, "media_bps": 0.0}
    total_bps = 0.0
    pnl_janela = 0.0
    trades: list[float] = []
    for i in range(1, len(closes)):
        ret_bps = (closes[i] - closes[i - 1]) / closes[i - 1] * 10000.0 if closes[i - 1] > 0 else 0.0
        pnl = estados[i - 1] * ret_bps
        total_bps += pnl
        if estados[i] != estados[i - 1]:
            trades.append(pnl_janela)
            pnl_janela = 0.0
        else:
            pnl_janela += pnl
    trades.append(pnl_janela)
    ganhos = sum(1 for t in trades if t > 0)
    return {
        "total_bps": total_bps,
        "trades": len(trades),
        "win_rate": (ganhos / len(trades) * 100.0) if trades else 0.0,
        "media_bps": (total_bps / len(trades)) if trades else 0.0,
    }


def main() -> int:
    host = sys.argv[1] if len(sys.argv) > 1 else "127.0.0.1"
    porta = int(sys.argv[2]) if len(sys.argv) > 2 else 6379
    r = redis.Redis(host=host, port=porta, db=0, decode_responses=True, protocol=2)
    presets = [("CURTA 1", 1), ("ATUAL 3", 3), ("LONGA 5", 5), ("LONGA 8", 8)]
    resumo = {nome: {"total": 0.0, "trades": 0, "ganhos": 0, "media": 0.0} for nome, _ in presets}
    por_ativo: dict[str, dict[str, float]] = {}
    ativos = 0
    for chave in sorted(r.keys("b3:historico:velas1m:*")):
        ativo = chave.split(":")[-1]
        try:
            velas = json.loads(r.get(chave) or "[]")
        except Exception:
            continue
        closes = [
            float(v.get("c", v.get("close", 0)) or 0)
            for v in velas
            if isinstance(v, dict) and float(v.get("c", v.get("close", 0)) or 0) > 0
        ]
        if len(closes) < 50:
            continue
        ativos += 1
        por_ativo[ativo] = {}
        for nome, conf in presets:
            res = backtest(closes, conf)
            por_ativo[ativo][nome] = res["total_bps"]
            resumo[nome]["total"] += res["total_bps"]
            resumo[nome]["trades"] += res["trades"]
            resumo[nome]["media"] += res["total_bps"]
            resumo[nome]["ganhos"] += round(res["win_rate"] / 100.0 * res["trades"])
    if not ativos:
        print("nenhuma vela M1 no Redis")
        return 1
    print(f"Ativos analisados: {ativos} (velas M1, MACD 12/26/9, sem custos)")
    print(f"{'JANELA':<10} {'SOMA bps':>12} {'TRADES':>8} {'WIN %':>8} {'MEDIA/Trade':>12}")
    for nome, _ in presets:
        it = resumo[nome]
        wr = (it["ganhos"] / it["trades"] * 100.0) if it["trades"] else 0.0
        media = (it["total"] / it["trades"]) if it["trades"] else 0.0
        print(f"{nome:<10} {it['total']:>12.1f} {it['trades']:>8d} {wr:>8.1f} {media:>12.2f}")
    print()
    print("Soma por ativo (bps):")
    cab = f"{'ATIVO':<8}" + "".join(f"{nome:>12}" for nome, _ in presets)
    print(cab)
    for ativo, valores in por_ativo.items():
        linha = f"{ativo:<8}" + "".join(f"{valores[nome]:>12.1f}" for nome, _ in presets)
        print(linha)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
