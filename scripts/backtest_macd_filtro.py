"""Backtest do filtro MACD (histograma direcao_macd): estrito vs relaxado.

Estrito: bloqueia entrada quando o lado do sinal contradiz o sinal do histograma
(COMPRA so com hist>0, VENDA so com hist<0). Relaxado: aceita todos os sinais.

Aproximacao: o sinal de entrada e a direcao do ultimo movimento de preco
(close[i] vs close[i-1]) — proxy do sinal de absorcao, que nao esta salvo.
A entrada ocorre no fechamento da barra i e a saida H barras depois.
Sem custos. Resultado em bps.
"""
from __future__ import annotations

import json
import sys

try:
    import redis
except ImportError:
    print("precisa do pacote redis")
    raise SystemExit(1)


def macd_hist(closes):
    a_c, a_l, a_s = 2.0 / 13.0, 2.0 / 27.0, 2.0 / 10.0
    pc = pl = 0.0
    sc = 0.0
    out = []
    for i, p in enumerate(closes):
        if not (p > 0):
            out.append(0.0)
            continue
        if i == 0 or pc == 0.0 or pl == 0.0:
            pc = pl = p
            sc = 0.0
        else:
            pc = p * a_c + pc * (1 - a_c)
            pl = p * a_l + pl * (1 - a_l)
        macd_bps = (pc - pl) / p * 10000.0
        sc = macd_bps * a_s + sc * (1 - a_s)
        out.append(macd_bps)
    return out


def run(closes, hist, horizonte):
    """Retorna (pnl_estrito, n_estrito, pnl_relax, n_relax)."""
    n = len(closes)
    pe = pr = 0.0
    ne = nr = 0
    wins_e = wins_r = 0
    for i in range(1, n - horizonte):
        if closes[i - 1] <= 0 or closes[i] <= 0:
            continue
        if closes[i] > closes[i - 1]:
            sinal = "COMPRA"
        elif closes[i] < closes[i - 1]:
            sinal = "VENDA"
        else:
            continue
        h = hist[i]
        permitido_estrito = (sinal == "COMPRA" and h > 0) or (sinal == "VENDA" and h < 0)
        # relaxado: sempre permite
        for modo, permitido in (("estrito", permitido_estrito), ("relax", True)):
            if not permitido:
                continue
            ret = (closes[i + horizonte] - closes[i]) / closes[i] * 10000.0
            if sinal == "VENDA":
                ret = -ret
            if modo == "estrito":
                pe += ret
                ne += 1
                if ret > 0:
                    wins_e += 1
            else:
                pr += ret
                nr += 1
                if ret > 0:
                    wins_r += 1
    return pe, ne, wins_e, pr, nr, wins_r


def main():
    host = sys.argv[1] if len(sys.argv) > 1 else "127.0.0.1"
    porta = int(sys.argv[2]) if len(sys.argv) > 2 else 6379
    db = int(sys.argv[3]) if len(sys.argv) > 3 else 0
    r = redis.Redis(host=host, port=porta, db=db, decode_responses=True, protocol=2)
    horizontes = [1, 3, 5, 10]
    ativos = 0
    agg = {h: {"pe": 0.0, "ne": 0, "we": 0, "pr": 0.0, "nr": 0, "wr": 0} for h in horizontes}
    por_ativo = {}
    for chave in sorted(r.keys("b3:historico:velas1m:*")):
        ativo = chave.split(":")[-1]
        try:
            velas = json.loads(r.get(chave) or "[]")
        except Exception:
            continue
        closes = [float(v.get("c", v.get("close", 0)) or 0) for v in velas if isinstance(v, dict)]
        closes = [c for c in closes if c > 0]
        if len(closes) < 60:
            continue
        hist = macd_hist(closes)
        ativos += 1
        por_ativo[ativo] = {}
        for h in horizontes:
            pe, ne, we, pr, nr, wr = run(closes, hist, h)
            por_ativo[ativo][h] = (pe, ne, we, pr, nr, wr)
            agg[h]["pe"] += pe
            agg[h]["ne"] += ne
            agg[h]["we"] += we
            agg[h]["pr"] += pr
            agg[h]["nr"] += nr
            agg[h]["wr"] += wr
    if not ativos:
        print("nenhuma vela M1")
        return 1
    print(f"DB {db} - Ativos: {ativos} (M1, MACD 12/26/9, sem custos, proxy de sinal = direcao do fechamento)")
    print()
    for h in horizontes:
        a = agg[h]
        we_rate = (a["we"] / a["ne"] * 100) if a["ne"] else 0.0
        wr_rate = (a["wr"] / a["nr"] * 100) if a["nr"] else 0.0
        me = a["pe"] / a["ne"] if a["ne"] else 0.0
        mr = a["pr"] / a["nr"] if a["nr"] else 0.0
        print(f"Horizonte {h} barras:")
        print(f"  ESTRITO : pnl={a['pe']:>10.1f} bps  trades={a['ne']:>6}  win={we_rate:>5.1f}%  media/trade={me:>7.2f}")
        print(f"  RELAXADO: pnl={a['pr']:>10.1f} bps  trades={a['nr']:>6}  win={wr_rate:>5.1f}%  media/trade={mr:>7.2f}")
        print(f"  Delta pnl (relax-estrito) = {a['pr']-a['pe']:>+10.1f} bps   trades extras = {a['nr']-a['ne']}")
        print()
    print("Por ativo (pnl total bps, horizonte 5):")
    h = 5
    print(f"{'ATIVO':<10} {'ESTRITO':>10} {'TRADES_E':>9} {'RELAX':>10} {'TRADES_R':>9} {'DELTA':>10}")
    for ativo, v in por_ativo.items():
        pe, ne, we, pr, nr, wr = v[h]
        print(f"{ativo:<10} {pe:>10.1f} {ne:>9} {pr:>10.1f} {nr:>9} {pr-pe:>+10.1f}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
