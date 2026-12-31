"""Otimizador automatico de parciais (P1, P2, trailing) e alvo por ativo usando medicoes do Laboratorio.

Le os caminhos reais de preco coletados em ``dados/caminhos`` e ``dados/caminhos_b3``,
calcula a distribuicao empirica de MFE/MAE por ativo e executa replay tick-a-tick
da regra 2/1/1 (50% na P1 + Break-Even positivo, 25% na P2, 25% no trailing/alvo)
para determinar individualmente os melhores parametros de cada ativo.
"""

from __future__ import annotations

import glob
import json
import math
import os
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    from backend_api.otimizador_renko import (
        PONTOS_POR_ATIVO,
        custo_rt_bps_ativo,
        tick_negociacao_ativo,
    )
except ImportError:
    from otimizador_renko import (  # type: ignore
        PONTOS_POR_ATIVO,
        custo_rt_bps_ativo,
        tick_negociacao_ativo,
    )

try:
    from core_engine.seguranca_usd import normalizar_parametros, padrao_para_ativo
except ImportError:
    from seguranca_usd import normalizar_parametros, padrao_para_ativo  # type: ignore

_RAIZ = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
PASTAS_CAMINHOS_PADRAO: Tuple[str, ...] = (
    os.path.join(_RAIZ, "dados", "caminhos"),
    os.path.join(_RAIZ, "dados", "caminhos_b3"),
)
CACHE_OTIMIZACAO_PATH = os.path.join(_RAIZ, "dados", "otimizacao_parciais_cache.json")

MIN_PONTOS_CAMINHO = 10
MIN_TRADES_PADRAO = 5

CONTRATO_UNIDADES: Dict[str, float] = {
    "USTEC": 1.0,
    "US500": 1.0,
    "HK50": 1.0,
    "BTCUSD": 1.0,
    "XAUUSD": 100.0,
    "EURUSD": 100000.0,
    "GBPUSD": 100000.0,
    "AUDUSD": 100000.0,
    "USDCAD": 100000.0,
    "USDCHF": 100000.0,
    "AUDCAD": 100000.0,
    "USDJPY": 100000.0,
    "AUDJPY": 100000.0,
    "CADJPY": 100000.0,
    "NZDJPY": 100000.0,
    "SGDJPY": 100000.0,
}

LOTES_REFERENCIA: Dict[str, float] = {
    "USTEC": 0.28,
    "US500": 1.00,
    "HK50": 1.00,
    "BTCUSD": 0.04,
    "XAUUSD": 0.04,
    "EURUSD": 0.76,
    "GBPUSD": 0.76,
    "AUDUSD": 0.56,
    "USDCAD": 0.60,
    "USDCHF": 0.56,
    "AUDCAD": 0.40,
    "USDJPY": 0.92,
    "AUDJPY": 0.56,
    "CADJPY": 0.56,
}


def _percentil(valores: Sequence[float], q: float) -> float:
    if not valores:
        return 0.0
    ord_v = sorted(valores)
    if len(ord_v) == 1:
        return float(ord_v[0])
    pos = max(0.0, min(1.0, float(q))) * (len(ord_v) - 1)
    lo = int(math.floor(pos))
    hi = int(math.ceil(pos))
    if lo == hi:
        return float(ord_v[lo])
    frac = pos - lo
    return float(ord_v[lo] * (1.0 - frac) + ord_v[hi] * frac)


def _arredondar_passo(valor: float, passo: float) -> float:
    if valor <= 0:
        return 0.0
    if passo > 0:
        v = round(valor / passo) * passo
        casas = max(0, min(6, -int(math.floor(math.log10(passo))) + 1)) if passo < 1 else 2
        return round(max(passo, v), casas)
    return round(valor, 5)


def lote_referencia_ativo(ativo: str, lotes_custom: Optional[Dict[str, float]] = None) -> float:
    sym = str(ativo or "").strip().upper()
    if lotes_custom and sym in lotes_custom and float(lotes_custom[sym]) > 0:
        return float(lotes_custom[sym])
    if sym.startswith(("WIN", "IND", "WDO", "DOL")):
        return 4.0
    env_val = os.getenv(f"EXECUTOR_LOTE_{sym}", "").strip()
    if env_val:
        try:
            fv = float(env_val)
            if fv > 0:
                return fv
        except ValueError:
            pass
    return float(LOTES_REFERENCIA.get(sym, 0.10))


def usd_por_ponto(ativo: str, preco_ref: float, lote: float) -> float:
    """Valor financeiro aproximado de 1.0 ponto de variacao no lote informado."""
    sym = str(ativo or "").strip().upper()
    if lote <= 0 or preco_ref <= 0:
        return 0.0
    if sym.startswith(("WIN", "IND")):
        return 0.20 * lote
    if sym.startswith(("WDO", "DOL")):
        return 10.0 * lote
    unidades = CONTRATO_UNIDADES.get(sym, 1.0)
    if sym.endswith("JPY") or sym.startswith("USD") or sym == "AUDCAD":
        return (unidades * lote) / preco_ref
    return unidades * lote


def carregar_caminhos_por_ativo(
    pastas: Optional[Sequence[str]] = None,
    min_pontos: int = MIN_PONTOS_CAMINHO,
) -> Dict[str, List[Dict[str, Any]]]:
    """Carrega todos os caminhos de preco validos agrupados por ativo."""
    dirs = pastas if pastas is not None else PASTAS_CAMINHOS_PADRAO
    por_ativo: Dict[str, List[Dict[str, Any]]] = {}

    for pasta in dirs:
        if not pasta or not os.path.isdir(pasta):
            continue
        for caminho in sorted(glob.glob(os.path.join(pasta, "*.json"))):
            try:
                with open(caminho, "r", encoding="utf-8") as f:
                    dados = json.load(f)
            except Exception:
                continue
            if not isinstance(dados, dict):
                continue
            pontos_raw = dados.get("pontos")
            if not isinstance(pontos_raw, list) or len(pontos_raw) < min_pontos:
                continue
            sym = str(dados.get("ativo") or "").strip().upper()
            lado = str(dados.get("lado") or "").strip().upper()
            if not sym or lado not in {"COMPRA", "VENDA"}:
                continue
            try:
                entrada = float(dados.get("preco_entrada") or 0.0)
            except (TypeError, ValueError):
                continue
            if entrada <= 0 or not math.isfinite(entrada):
                continue
            sinal = 1.0 if lado == "COMPRA" else -1.0

            precos: List[float] = []
            favs: List[float] = []
            mfe = 0.0
            mae = 0.0
            for pt in pontos_raw:
                if not isinstance(pt, (list, tuple)) or len(pt) < 2:
                    continue
                try:
                    px = float(pt[1])
                except (TypeError, ValueError):
                    continue
                if px <= 0 or not math.isfinite(px):
                    continue
                precos.append(px)
                fav = (px - entrada) * sinal
                favs.append(fav)
                if fav > mfe:
                    mfe = fav
                if fav < 0 and (-fav) > mae:
                    mae = -fav

            if len(precos) < min_pontos:
                continue

            por_ativo.setdefault(sym, []).append(
                {
                    "entrada": entrada,
                    "sinal": sinal,
                    "precos": precos,
                    "favs": favs,
                    "mfe_pts": mfe,
                    "mae_pts": mae,
                }
            )

    return por_ativo


def _simular_parciais_favs(
    favs: Sequence[float],
    p1: float,
    p2: float,
    trailing_dist: float,
    alvo: float,
    stop: float,
    be_offset: float,
    custo_pts: float = 0.0,
) -> Tuple[float, bool, bool, bool]:
    """Versao rapida de replay usando desvios favoraveis pre-calculados."""
    w1, w2, w_resto = 0.50, 0.25, 0.25
    p1_hit = False
    p2_hit = False
    alvo_hit = False
    be_hit = False
    trailing_ativo = False
    pnl_bruto = 0.0
    pico_fav = 0.0
    ultimo_fav = 0.0
    encerrado = False

    for fav in favs:
        ultimo_fav = fav
        if fav > pico_fav:
            pico_fav = fav

        if not p1_hit and fav >= p1:
            p1_hit = True
            be_hit = True
            pnl_bruto += w1 * p1

        if p1_hit and not p2_hit and fav >= p2:
            p2_hit = True
            trailing_ativo = True
            pnl_bruto += w2 * p2

        if p1_hit and p2_hit and alvo > 0 and fav >= alvo:
            alvo_hit = True
            pnl_bruto += w_resto * alvo
            encerrado = True
            break

        if trailing_ativo and trailing_dist > 0 and fav <= (pico_fav - trailing_dist):
            pnl_bruto += w_resto * (be_offset if be_offset > fav else fav)
            encerrado = True
            break

        if be_hit and fav <= be_offset:
            w_aberto = (0.0 if p1_hit else w1) + (0.0 if p2_hit else w2) + w_resto
            pnl_bruto += w_aberto * be_offset
            encerrado = True
            break

        if not be_hit and stop > 0 and fav <= -stop:
            pnl_bruto += -stop
            encerrado = True
            break

    if not encerrado:
        w_aberto = (0.0 if p1_hit else w1) + (0.0 if p2_hit else w2) + w_resto
        pnl_bruto += w_aberto * ultimo_fav

    return pnl_bruto - custo_pts, p1_hit, p2_hit, alvo_hit


def simular_parciais_caminho(
    entrada: float,
    sinal: float,
    precos: Sequence[float],
    p1: float,
    p2: float,
    trailing_dist: float,
    alvo: float,
    stop: float,
    be_offset: float,
    custo_pts: float = 0.0,
) -> Dict[str, Any]:
    """Executa replay da regra 2/1/1 (50% P1 + BE, 25% P2, 25% trailing/alvo) em um caminho."""
    favs = [(px - entrada) * sinal for px in precos]
    pnl, p1_hit, p2_hit, alvo_hit = _simular_parciais_favs(
        favs, p1, p2, trailing_dist, alvo, stop, be_offset, custo_pts=custo_pts
    )
    return {
        "pnl_pts": pnl,
        "p1_hit": p1_hit,
        "p2_hit": p2_hit,
        "alvo_hit": alvo_hit,
    }


def _gerar_grade_candidatos(
    ativo: str,
    mfes: Sequence[float],
    maes: Sequence[float],
    passo: float,
    custo_pts: float,
) -> Tuple[List[Tuple[float, float, float, float]], float]:
    """Gera grade de (p1, p2, trailing_dist, alvo) ancorada nos quantis empiricos do ativo."""
    mfe_p30 = _percentil(mfes, 0.30)
    mfe_p50 = _percentil(mfes, 0.50)
    mfe_p65 = _percentil(mfes, 0.65)
    mfe_p80 = _percentil(mfes, 0.80)
    mfe_p90 = _percentil(mfes, 0.90)
    mae_p75 = _percentil(maes, 0.75)

    piso = max(passo, custo_pts * 1.5)
    stop_ref = _arredondar_passo(max(piso * 2.0, mae_p75 if mae_p75 > 0 else mfe_p50 * 1.2), passo)

    p1_brutos = [mfe_p30, mfe_p50 * 0.75, mfe_p50, mfe_p65 * 0.85]
    p1_set = sorted({_arredondar_passo(max(piso, v), passo) for v in p1_brutos if v > 0})
    if not p1_set:
        p1_set = [_arredondar_passo(piso * 2.0, passo)]

    candidatos: List[Tuple[float, float, float, float]] = []
    vistos = set()
    for p1 in p1_set:
        for mult_p2 in (1.6, 2.0, 2.5):
            p2 = _arredondar_passo(max(p1 + passo, p1 * mult_p2, mfe_p65 if mult_p2 == 2.0 else 0.0), passo)
            if p2 <= p1:
                continue
            for mult_ts in (0.30, 0.45):
                ts_dist = _arredondar_passo(max(passo, p2 * mult_ts), passo)
                for alvo_cand in (mfe_p80, mfe_p90, p2 * 1.4, p2 * 1.8):
                    alvo = _arredondar_passo(max(p2 + passo, alvo_cand), passo)
                    chave = (p1, p2, ts_dist, alvo)
                    if chave not in vistos:
                        vistos.add(chave)
                        candidatos.append(chave)

    return candidatos, stop_ref


def calcular_maos_e_projecao(
    ativo: str,
    p1_pts: float,
    p2_pts: float,
    alvo_pts: float,
    stop_ref_pts: float,
    preco_medio: float,
) -> Dict[str, Any]:
    """Calcula mao minima, media e maxima (2/1/1) com projecao financeira por ativo."""
    sym = str(ativo or "").strip().upper()
    eh_b3 = sym.startswith(("WIN", "IND", "WDO", "DOL"))
    up = usd_por_ponto(sym, preco_medio, 1.0)
    ganho_211_por_lote = (0.50 * p1_pts + 0.25 * p2_pts + 0.25 * alvo_pts) * up

    if eh_b3:
        lote_min = 4.0
        meta = 100.0
        raw_med = (meta / ganho_211_por_lote) if ganho_211_por_lote > 0 else 4.0
        lote_med = float(max(4, int(round(raw_med / 4.0) * 4)))
        lote_med = min(lote_med, 12.0)
        lote_max = min(20.0, lote_med * 2.0)
        moeda = "BRL"
    else:
        lote_min = 0.04
        # Media financeira de XAUUSD (0.04) e BTCUSD (0.04) ~= US$ 20.84 no ciclo 2/1/1
        meta = 20.84
        if sym in ("BTCUSD", "XAUUSD"):
            lote_med = 0.04
            lote_max = 0.08
        else:
            raw_med = (meta / ganho_211_por_lote) if ganho_211_por_lote > 0 else 0.20
            lote_med = round(min(1.00, max(0.04, round(raw_med / 0.04) * 0.04)), 2)
            lote_max = round(min(1.20, max(lote_med * 1.5, 0.12)) / 0.04) * 0.04
        moeda = "USD"

    def _proj(lote: float) -> Dict[str, Any]:
        return {
            "lote": round(lote, 2),
            "p1": round(0.50 * p1_pts * up * lote, 2),
            "p2": round(0.25 * p2_pts * up * lote, 2),
            "alvo": round(0.25 * alvo_pts * up * lote, 2),
            "total_211": round(ganho_211_por_lote * lote, 2),
            "stop_ref": round(stop_ref_pts * up * lote, 2),
        }

    return {
        "moeda": moeda,
        "minima": _proj(lote_min),
        "media": _proj(lote_med),
        "maxima": _proj(lote_max),
    }


def otimizar_ativo_parciais(
    ativo: str,
    caminhos: Sequence[Dict[str, Any]],
    lote_ref: Optional[float] = None,
) -> Optional[Dict[str, Any]]:
    """Determina os melhores valores de P1, P2, trailing e alvo para um ativo."""
    sym = str(ativo or "").strip().upper()
    if not caminhos:
        return None

    entradas = [float(c["entrada"]) for c in caminhos if float(c["entrada"]) > 0]
    if not entradas:
        return None
    preco_medio = sum(entradas) / len(entradas)
    point = PONTOS_POR_ATIVO.get(sym, 0.0)
    tick = tick_negociacao_ativo(sym, point)
    passo = tick if tick > 0 else max(preco_medio * 0.0001, 1e-5)

    custo_bps = custo_rt_bps_ativo(sym)
    custo_pts = preco_medio * (custo_bps / 10000.0)
    mfes = [float(c["mfe_pts"]) for c in caminhos]
    maes = [float(c["mae_pts"]) for c in caminhos]

    candidatos, stop_ref = _gerar_grade_candidatos(sym, mfes, maes, passo, custo_pts)
    melhor: Optional[Dict[str, Any]] = None
    favs_lista = [
        c["favs"] if "favs" in c else [(px - float(c["entrada"])) * float(c["sinal"]) for px in c["precos"]]
        for c in caminhos
    ]

    for p1, p2, ts_dist, alvo in candidatos:
        be_offset = _arredondar_passo(max(passo, p1 * 0.15), passo)
        if be_offset >= p1:
            be_offset = max(0.0, p1 - passo)
        stop_eff = _arredondar_passo(min(stop_ref, max(p1 * 1.4, p2)), passo)

        pnls: List[float] = []
        p1_hits = p2_hits = alvo_hits = 0
        equity = 0.0
        pico_eq = 0.0
        max_dd = 0.0
        soma_ganhos = 0.0
        soma_perdas = 0.0

        for favs in favs_lista:
            pnl, p1_h, p2_h, alvo_h = _simular_parciais_favs(
                favs=favs,
                p1=p1,
                p2=p2,
                trailing_dist=ts_dist,
                alvo=alvo,
                stop=stop_eff,
                be_offset=be_offset,
                custo_pts=custo_pts,
            )
            pnls.append(pnl)
            if p1_h:
                p1_hits += 1
            if p2_h:
                p2_hits += 1
            if alvo_h:
                alvo_hits += 1
            if pnl > 0:
                soma_ganhos += pnl
            elif pnl < 0:
                soma_perdas += abs(pnl)
            equity += pnl
            if equity > pico_eq:
                pico_eq = equity
            dd = pico_eq - equity
            if dd > max_dd:
                max_dd = dd

        n = len(pnls)
        p1_pct = (p1_hits / n) * 100.0
        if p1_pct < 25.0:
            continue

        pnl_total = sum(pnls)
        pnl_medio = pnl_total / n
        win_rate = (sum(1 for x in pnls if x > 0) / n) * 100.0
        pf = (soma_ganhos / soma_perdas) if soma_perdas > 1e-9 else (10.0 if soma_ganhos > 0 else 0.0)
        fator_dd = max(max_dd, p1)
        score = (pnl_total * min(pf, 4.0)) / fator_dd

        if melhor is None or score > melhor["_score"]:
            melhor = {
                "_score": score,
                "p1_pts": p1,
                "p2_pts": p2,
                "be_offset_pts": be_offset,
                "trailing_dist_pts": ts_dist,
                "alvo_pts": alvo,
                "stop_ref_pts": stop_eff,
                "pnl_total_pts": round(pnl_total, 5),
                "pnl_medio_pts": round(pnl_medio, 5),
                "win_rate_pct": round(win_rate, 1),
                "profit_factor": round(pf, 2),
                "max_dd_pts": round(max_dd, 5),
                "p1_hit_pct": round(p1_pct, 1),
                "p2_hit_pct": round((p2_hits / n) * 100.0, 1),
                "alvo_hit_pct": round((alvo_hits / n) * 100.0, 1),
            }

    if melhor is None:
        return None

    lote = lote_referencia_ativo(sym) if lote_ref is None else float(lote_ref)
    val_pt = usd_por_ponto(sym, preco_medio, lote)
    moeda = "BRL" if sym.startswith(("WIN", "IND", "WDO", "DOL")) else "USD"

    seg_bruta = {
        "break_even_usd": round(melhor["p1_pts"] * val_pt, 2),
        "trailing_gatilho_usd": round(melhor["p2_pts"] * val_pt, 2),
        "trailing_distancia_usd": round(melhor["trailing_dist_pts"] * val_pt, 2),
    }
    seg_norm = normalizar_parametros(seg_bruta, ativo=sym)
    alvo_usd = round(melhor["alvo_pts"] * val_pt, 2)
    maos = calcular_maos_e_projecao(
        sym,
        melhor["p1_pts"],
        melhor["p2_pts"],
        melhor["alvo_pts"],
        melhor["stop_ref_pts"],
        preco_medio,
    )

    melhor.pop("_score", None)
    return {
        "ativo": sym,
        "amostras": len(caminhos),
        "moeda": moeda,
        "lote_referencia": lote,
        "preco_medio_ref": round(preco_medio, 5),
        "mfe_mediano_pts": round(_percentil(mfes, 0.50), 5),
        "mfe_p75_pts": round(_percentil(mfes, 0.75), 5),
        "mae_mediano_pts": round(_percentil(maes, 0.50), 5),
        **melhor,
        "maos": maos,
        "seguranca_sugerida": {
            "break_even_usd": round(seg_norm["break_even_usd"], 2),
            "trailing_gatilho_usd": round(seg_norm["trailing_gatilho_usd"], 2),
            "trailing_distancia_usd": round(seg_norm["trailing_distancia_usd"], 2),
            "alvo_usd": alvo_usd,
        },
        "seguranca_padrao_atual": padrao_para_ativo(sym),
        "giro_sugerido": otimizar_giro_ativo(sym, caminhos),
    }


def otimizar_giro_ativo(
    ativo: str,
    caminhos: Sequence[Dict[str, Any]],
    max_caminhos: int = 6,
) -> Optional[Dict[str, Any]]:
    """Calibra max_lado (numero de giros), espaco_bricks e stop_emerg por ativo nos caminhos."""
    try:
        from core_engine.giro_renko import GiroRenko
    except ImportError:
        return None

    sym = (ativo or "").strip().upper()
    validos = [c for c in caminhos if isinstance(c.get("precos"), list) and len(c["precos"]) >= 50]
    if not validos:
        return None
    amostra = validos[-max_caminhos:]
    eh_b3 = sym.startswith("WIN") or sym.startswith("IND") or sym.startswith("WDO") or sym.startswith("DOL")
    stops = (120.0, 200.0) if eh_b3 else (15.0, 25.0)

    melhor: Optional[Dict[str, Any]] = None
    for esp in (1.0, 1.5, 2.0):
        for max_lado in (1, 2, 3):
            for stop_em in stops:
                pnl_tot = 0.0
                pior_flut = 0.0
                tps_tot = 0
                for idx_c, cam in enumerate(amostra):
                    giro = GiroRenko()
                    giro.hedge_espaco_bricks = esp
                    giro.hedge_espaco_por_ativo[sym] = esp
                    giro.hedge_max_por_lado = max_lado
                    giro.hedge_max_lado_por_ativo[sym] = max_lado
                    giro.hedge_stop_emerg_usd = stop_em
                    giro.hedge_stop_emerg_por_ativo[sym] = stop_em
                    t0 = 1700000000.0 + idx_c * 3600.0
                    for i, px in enumerate(cam["precos"]):
                        fpx = float(px)
                        giro.processar(
                            sym,
                            {"bid": fpx, "ask": fpx, "last": fpx, "dentro_horario": True, "delta": 0.0},
                            pausado=False,
                            agora=t0 + i * 0.5,
                        )
                        fl = float((giro._estado(sym).get("hedge") or {}).get("flutuante_brl") or 0.0)
                        if fl < pior_flut:
                            pior_flut = fl
                    h = giro._estado(sym).get("hedge") or {}
                    pnl_tot += float(h.get("pnl_total_brl") or 0.0) + float(h.get("flutuante_brl") or 0.0)
                    tps_tot += int(h.get("tps") or 0)

                cand = {
                    "max_lado": int(max_lado),
                    "espaco_bricks": float(esp),
                    "stop_emerg_usd": float(stop_em),
                    "pnl_simulado": round(pnl_tot, 2),
                    "pior_flutuante": round(pior_flut, 2),
                    "tps": int(tps_tot),
                    "caminhos_avaliados": len(amostra),
                }
                if melhor is None or (cand["pnl_simulado"], cand["pior_flutuante"]) > (
                    melhor["pnl_simulado"],
                    melhor["pior_flutuante"],
                ):
                    melhor = cand
    return melhor


def ler_cache_otimizacao_parciais(cache_path: str = CACHE_OTIMIZACAO_PATH) -> Optional[Dict[str, Any]]:
    """Le o resultado em disco da ultima calibracao de parciais sem reprocessar os JSONs."""
    if not cache_path or not os.path.isfile(cache_path):
        return None
    try:
        with open(cache_path, "r", encoding="utf-8") as f:
            dec = json.load(f)
        return dec if isinstance(dec, dict) else None
    except Exception:
        return None


def contar_caminhos_disponiveis(pastas: Optional[Sequence[str]] = None) -> int:
    """Conta rapidamente quantos caminhos JSON existem nas pastas monitoradas."""
    dirs = pastas if pastas is not None else PASTAS_CAMINHOS_PADRAO
    total = 0
    for pasta in dirs:
        if not pasta or not os.path.isdir(pasta):
            continue
        try:
            total += sum(1 for nome in os.listdir(pasta) if nome.endswith(".json"))
        except Exception:
            continue
    return total


def otimizar_parciais_laboratorio(
    pastas: Optional[Sequence[str]] = None,
    lotes_por_ativo: Optional[Dict[str, float]] = None,
    min_trades: int = MIN_TRADES_PADRAO,
    salvar_cache: bool = True,
    janela_recente: int = 0,
) -> Dict[str, Any]:
    """Otimiza P1, P2, trailing e alvo individualmente para todos os ativos medidos."""
    por_ativo = carregar_caminhos_por_ativo(pastas=pastas)
    resultados: Dict[str, Dict[str, Any]] = {}
    ignorados: Dict[str, int] = {}

    for sym in sorted(por_ativo.keys()):
        lista = por_ativo[sym]
        if janela_recente > 0 and len(lista) > janela_recente:
            lista = lista[-janela_recente:]
        if len(lista) < min_trades:
            ignorados[sym] = len(lista)
            continue
        lote_ref = lotes_por_ativo.get(sym) if lotes_por_ativo else None
        res = otimizar_ativo_parciais(sym, lista, lote_ref=lote_ref)
        if res is not None:
            resultados[sym] = res

    out = {
        "versao": "parciais_lab_v1",
        "gerado_em": datetime.now(timezone.utc).isoformat(),
        "total_ativos_calibrados": len(resultados),
        "ativos": resultados,
        "ignorados_poucas_amostras": ignorados,
    }
    if salvar_cache and pastas is None:
        try:
            os.makedirs(os.path.dirname(CACHE_OTIMIZACAO_PATH), exist_ok=True)
            with open(CACHE_OTIMIZACAO_PATH, "w", encoding="utf-8") as f:
                json.dump(out, f, ensure_ascii=False, indent=2)
        except Exception:
            pass
    return out


async def aplicar_parciais_no_redis(
    redis: Any,
    resultado: Dict[str, Any],
    chave_seguranca: str = "b3:config:seguranca",
    chave_alvos: str = "b3:config:alvos_lab",
    chave_giro: str = "b3:config:giro_lab",
    apenas_ativos: Optional[Sequence[str]] = None,
) -> Dict[str, Any]:
    """Persiste os melhores valores de parciais e alvo por ativo no Redis."""
    if redis is None:
        return {"ok": False, "erro": "Redis indisponivel", "aplicados": []}

    ativos_map = resultado.get("ativos") if isinstance(resultado, dict) else None
    if not isinstance(ativos_map, dict) or not ativos_map:
        return {"ok": False, "erro": "Nenhum ativo calibrado para aplicar", "aplicados": []}

    filtro = {str(a).strip().upper() for a in apenas_ativos} if apenas_ativos else None
    pipe = redis.pipeline()
    aplicados: List[str] = []

    for sym, item in ativos_map.items():
        sym_up = str(sym).strip().upper()
        if filtro is not None and sym_up not in filtro:
            continue
        seg = item.get("seguranca_sugerida") or {}
        seg_payload = {
            "break_even_usd": float(seg.get("break_even_usd") or 0.0),
            "trailing_gatilho_usd": float(seg.get("trailing_gatilho_usd") or 0.0),
            "trailing_distancia_usd": float(seg.get("trailing_distancia_usd") or 0.0),
        }
        alvo_payload = {
            "ativo": sym_up,
            "p1_pts": item.get("p1_pts"),
            "p2_pts": item.get("p2_pts"),
            "trailing_dist_pts": item.get("trailing_dist_pts"),
            "alvo_pts": item.get("alvo_pts"),
            "alvo_usd": seg.get("alvo_usd"),
            "amostras": item.get("amostras"),
            "atualizado_em": resultado.get("gerado_em"),
        }
        pipe.hset(chave_seguranca, sym_up, json.dumps(seg_payload))
        pipe.hset(chave_alvos, sym_up, json.dumps(alvo_payload))
        giro_sug = item.get("giro_sugerido")
        if isinstance(giro_sug, dict) and giro_sug.get("max_lado"):
            giro_payload = {
                "ativo": sym_up,
                "max_lado": int(giro_sug["max_lado"]),
                "espaco_bricks": float(giro_sug.get("espaco_bricks") or 1.5),
                "stop_emerg_usd": float(giro_sug.get("stop_emerg_usd") or 25.0),
                "atualizado_em": resultado.get("gerado_em"),
            }
            pipe.hset(chave_giro, sym_up, json.dumps(giro_payload))
        aplicados.append(sym_up)

    if aplicados:
        await pipe.execute()

    return {"ok": True, "aplicados": aplicados, "total": len(aplicados)}
