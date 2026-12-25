"""Otimizador do bloco Renko para a estrategia MACD usando ticks ja coletados.

Le os pontos de preco dos arquivos de caminhos (``dados/caminhos`` ou
``dados/caminhos_b3``). Nao usa velas de 1 minuto: monta uma serie de ticks
em ordem cronologica, constroi tijolos Renko para cada tamanho de bloco
candidato calibrado por ativo e roda o MACD classico 12/26/9 no fechamento
dos tijolos.

Cada candidato desconta o custo round-trip real do ativo (spread + comissao +
folga de slippage em bps) e e avaliado por PnL LIQUIDO em bps, taxa de acerto,
fator de lucro e drawdown. Bricks menores que 2.5x o custo round-trip sao
marcados como abaixo do piso economico e evitados na recomendacao.
"""

from __future__ import annotations

import glob
import json
import math
import os
import re
from datetime import datetime, timezone
from typing import Any, Dict, Iterable, List, Optional, Sequence, Tuple

PONTOS_POR_ATIVO: Dict[str, float] = {
    "USTEC": 0.01,
    "US500": 0.01,
    "HK50": 0.01,
    "USDBRL": 0.0001,
    "BTCUSD": 0.01,
    "XAUUSD": 0.01,
    "USDJPY": 0.001,
    "AUDJPY": 0.001,
    "CADJPY": 0.001,
    "NZDJPY": 0.001,
    "SGDJPY": 0.001,
    "EURUSD": 0.00001,
    "GBPUSD": 0.00001,
    "AUDUSD": 0.00001,
    "AUDCAD": 0.00001,
    "USDCAD": 0.00001,
    "USDCHF": 0.00001,
}

# Tick minimo real de negociacao (B3: WIN=5 pts, WDO=0.5 pt).
TICK_POR_ATIVO: Dict[str, float] = {
    "WIN": 5.0,
    "IND": 5.0,
    "WDO": 0.5,
    "DOL": 0.5,
}

# Custo round-trip realista em bps (spread real MT5 + comissao real + folga slippage).
# Medido diretamente na Tickmill DEMO 25408677 e XP DEMO 50534540.
CUSTO_RT_BPS_POR_ATIVO: Dict[str, float] = {
    "AUDCAD": 1.80,  # spread ~0.53 + comm ~0.92 + folga
    "AUDUSD": 1.60,  # spread ~0.31 + comm ~0.92 + folga
    "BTCUSD": 2.50,  # spread real ~2.12 (US$ 10) + folga
    "EURUSD": 0.90,  # spread ~0.00 + comm ~0.56 + folga
    "GBPUSD": 0.90,  # spread ~0.08 + comm ~0.47 + folga
    "USDCAD": 1.20,  # spread ~0.28 + comm ~0.60 + folga
    "USDCHF": 1.20,  # spread ~0.23 + comm ~0.60 + folga
    "USDJPY": 1.00,  # spread ~0.06 + comm ~0.60 + folga
    "XAUUSD": 0.80,  # spread ~0.28 + comm ~0.17 + folga
    "USTEC":  0.60,  # spread ~0.33 + folga
    "US500":  0.70,  # spread ~0.41 + folga
    "WIN":    0.50,  # ~5 pts + emolumentos RT
    "WDO":    1.30,  # ~0.5 pt + emolumentos R$ 2,20 RT
}

# Grade calibrada por ativo (em bps do preco), evitando tijolos menores que o custo.
GRADE_BPS_POR_ATIVO: Dict[str, Tuple[float, ...]] = {
    "BTCUSD": (6.0, 10.0, 16.0, 24.0, 36.0, 50.0, 75.0),
    "AUDCAD": (4.0, 6.0, 8.0, 12.0, 16.0, 24.0),
    "AUDUSD": (3.5, 5.0, 7.0, 10.0, 14.0, 20.0),
    "EURUSD": (2.5, 4.0, 6.0, 8.0, 12.0, 16.0),
    "GBPUSD": (3.0, 4.5, 6.5, 9.0, 13.0, 18.0),
    "USDCAD": (3.0, 4.5, 6.5, 9.0, 13.0, 18.0),
    "USDCHF": (3.0, 4.5, 6.5, 9.0, 13.0, 18.0),
    "USDJPY": (3.0, 4.5, 6.5, 9.0, 13.0, 18.0),
    "XAUUSD": (4.0, 6.0, 9.0, 12.0, 16.0, 24.0, 32.0),
    "USTEC":  (2.0, 3.0, 4.5, 6.5, 10.0, 15.0, 22.0),
    "US500":  (2.0, 3.0, 4.5, 6.5, 10.0, 15.0),
    "WIN":    (2.0, 3.0, 4.5, 6.0, 8.0, 12.0, 16.0),
    "WDO":    (3.0, 4.5, 6.0, 8.0, 12.0, 16.0),
}

CANDIDATOS_BPS: Tuple[float, ...] = (3.0, 4.5, 6.5, 9.0, 13.0, 18.0, 24.0)
CUSTO_RT_PADRAO_BPS = 1.20
MULT_PISO_ECONOMICO = 2.5  # Brick deve ter >= 2.5x o custo round-trip para ser economico
GAP_RESET_S = 300.0
MIN_TRADES = 10
MACD_FAST = 12.0
MACD_SLOW = 26.0
MACD_SIGNAL = 9.0
MACD_WARMUP = 5

_RE_ABERTO = re.compile(r'"aberto_em"\s*:\s*"([^"]+)"')


def _chave_perfil(ativo: str) -> str:
    sym = str(ativo or "").strip().upper()
    if sym in CUSTO_RT_BPS_POR_ATIVO:
        return sym
    if sym.startswith(("WIN", "IND")):
        return "WIN"
    if sym.startswith(("WDO", "DOL")):
        return "WDO"
    return sym


def custo_rt_bps_ativo(ativo: str) -> float:
    return CUSTO_RT_BPS_POR_ATIVO.get(_chave_perfil(ativo), CUSTO_RT_PADRAO_BPS)


def grade_bps_ativo(ativo: str) -> Tuple[float, ...]:
    return GRADE_BPS_POR_ATIVO.get(_chave_perfil(ativo), CANDIDATOS_BPS)


def tick_negociacao_ativo(ativo: str, point: float) -> float:
    sym = str(ativo or "").strip().upper()
    if sym.startswith(("WIN", "IND")):
        return TICK_POR_ATIVO["WIN"]
    if sym.startswith(("WDO", "DOL")):
        return TICK_POR_ATIVO["WDO"]
    return point if point > 0 else PONTOS_POR_ATIVO.get(sym, 0.0)


def _parse_iso_ts(valor: Any) -> Optional[float]:
    if not valor:
        return None
    texto = str(valor).strip()
    if texto.endswith("Z"):
        texto = texto[:-1] + "+00:00"
    try:
        dt = datetime.fromisoformat(texto)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def _parse_brick(valor: Any) -> float:
    try:
        v = float(valor)
    except (TypeError, ValueError):
        return 0.0
    return v if math.isfinite(v) and v > 0 else 0.0


def _inicio_arquivo(caminho: str) -> float:
    """Le o aberto_em do inicio do JSON sem carregar o arquivo inteiro."""
    try:
        with open(caminho, "r", encoding="utf-8", errors="ignore") as f:
            cabeca = f.read(2048)
        m = _RE_ABERTO.search(cabeca)
        if m:
            ts = _parse_iso_ts(m.group(1))
            if ts is not None:
                return ts
    except OSError:
        pass
    return 0.0


def _arquivos_do_ativo(pasta: str, ativo: str) -> List[Tuple[float, str]]:
    arquivos = glob.glob(os.path.join(pasta, f"{ativo}_*.json"))
    itens: List[Tuple[float, str]] = []
    for caminho in arquivos:
        try:
            ts = _inicio_arquivo(caminho)
            if ts <= 0:
                ts = os.path.getmtime(caminho)
        except OSError:
            continue
        itens.append((ts, caminho))
    itens.sort(key=lambda x: (x[0], x[1]))
    return itens


def carregar_ticks(pasta: str, ativo: str) -> Dict[str, Any]:
    """Monta a serie cronologica de ticks usando as janelas ja coletadas."""
    arquivos = _arquivos_do_ativo(pasta, ativo)
    serie: List[Tuple[float, float]] = []
    ultimo_ts = 0.0
    ultimo_preco = 0.0
    arquivos_usados = 0
    pontos_lidos = 0

    for inicio_arquivo, caminho in arquivos:
        try:
            with open(caminho, "r", encoding="utf-8", errors="ignore") as f:
                dados = json.load(f)
        except (OSError, json.JSONDecodeError):
            continue
        if not isinstance(dados, dict):
            continue
        pontos = dados.get("pontos")
        if not isinstance(pontos, list) or not pontos:
            continue
        inicio = _parse_iso_ts(dados.get("aberto_em")) or inicio_arquivo
        if inicio <= 0:
            continue
        arquivos_usados += 1
        for ponto in pontos:
            if not isinstance(ponto, (list, tuple)) or len(ponto) < 2:
                continue
            try:
                ms = float(ponto[0])
                preco = float(ponto[1])
            except (TypeError, ValueError):
                continue
            if not math.isfinite(ms) or not math.isfinite(preco) or preco <= 0:
                continue
            pontos_lidos += 1
            ts = inicio + ms / 1000.0
            if ts <= ultimo_ts + 1e-6:
                continue
            ultimo_ts = ts
            if preco == ultimo_preco:
                continue
            ultimo_preco = preco
            serie.append((ts, preco))

    segmentos: List[List[Tuple[float, float]]] = []
    atual: List[Tuple[float, float]] = []
    for item in serie:
        if atual and item[0] - atual[-1][0] > GAP_RESET_S:
            if len(atual) >= 2:
                segmentos.append(atual)
            atual = []
        atual.append(item)
    if len(atual) >= 2:
        segmentos.append(atual)

    return {
        "arquivos": arquivos_usados,
        "pontos_lidos": pontos_lidos,
        "pontos_unicos": len(serie),
        "segmentos": segmentos,
        "inicio": serie[0][0] if serie else None,
        "fim": serie[-1][0] if serie else None,
    }


def _gerar_candidatos(ativo: str, brick_atual: float, preco_ref: float, tick: float) -> List[float]:
    valores = set()
    if brick_atual > 0:
        valores.add(round(brick_atual, 8))
    for bps in grade_bps_ativo(ativo):
        bruto = preco_ref * bps / 10000.0
        if tick > 0:
            bruto = max(tick, round(bruto / tick) * tick)
        if bruto > 0:
            valores.add(round(bruto, 8))
    return sorted(valores)


def _simular(
    segmentos: Sequence[Sequence[Tuple[float, float]]],
    brick: float,
    custo_rt_bps: float = 0.0,
) -> Dict[str, Any]:
    """Constroi tijolos Renko e roda MACD 12/26/9 descontando o custo round-trip."""
    if brick <= 0:
        return {"tijolos": 0, "trades": 0, "pnl_bps": 0.0, "pnl_bruto_bps": 0.0, "custo_total_bps": 0.0}
    alfa_f = 2.0 / (MACD_FAST + 1.0)
    alfa_l = 2.0 / (MACD_SLOW + 1.0)
    alfa_s = 2.0 / (MACD_SIGNAL + 1.0)

    retornos_brutos: List[float] = []
    total_tijolos = 0

    for segmento in segmentos:
        if len(segmento) < 2:
            continue
        base = float(segmento[0][1])
        ema_f = base
        ema_l = base
        sinal = 0.0
        hist_ant: Optional[float] = None
        aquecidos = 0
        posicao = 0
        entrada = 0.0

        def ao_fechar_tijolo(preco_tijolo: float) -> None:
            nonlocal total_tijolos, ema_f, ema_l, sinal, hist_ant, aquecidos, posicao, entrada
            total_tijolos += 1
            ema_f = preco_tijolo * alfa_f + ema_f * (1.0 - alfa_f)
            ema_l = preco_tijolo * alfa_l + ema_l * (1.0 - alfa_l)
            macd_bps = (ema_f - ema_l) / preco_tijolo * 10000.0
            sinal = macd_bps * alfa_s + sinal * (1.0 - alfa_s)
            hist = macd_bps - sinal
            if hist_ant is not None and aquecidos >= MACD_WARMUP:
                if hist_ant <= 0.0 < hist:
                    if posicao == -1:
                        retornos_brutos.append((entrada - preco_tijolo) / entrada * 10000.0)
                    if posicao != 1:
                        posicao = 1
                        entrada = preco_tijolo
                elif hist_ant >= 0.0 > hist:
                    if posicao == 1:
                        retornos_brutos.append((preco_tijolo - entrada) / entrada * 10000.0)
                    if posicao != -1:
                        posicao = -1
                        entrada = preco_tijolo
            hist_ant = hist
            aquecidos += 1

        eps = brick * 1e-9
        for _ts, preco in segmento:
            diff = preco - base
            if diff >= brick - eps:
                passos = int((diff + eps) // brick)
                if passos > 2000:
                    passos = 2000
                for _ in range(max(1, passos)):
                    base += brick
                    ao_fechar_tijolo(base)
            elif -diff >= brick - eps:
                passos = int((-diff + eps) // brick)
                if passos > 2000:
                    passos = 2000
                for _ in range(max(1, passos)):
                    base -= brick
                    ao_fechar_tijolo(base)

        if posicao == 1:
            retornos_brutos.append((segmento[-1][1] - entrada) / entrada * 10000.0)
        elif posicao == -1:
            retornos_brutos.append((entrada - segmento[-1][1]) / entrada * 10000.0)

    trades = len(retornos_brutos)
    if trades == 0:
        return {
            "tijolos": total_tijolos,
            "trades": 0,
            "wins": 0,
            "losses": 0,
            "win_rate": None,
            "pnl_bps": 0.0,
            "pnl_bruto_bps": 0.0,
            "custo_total_bps": 0.0,
            "avg_trade_bps": None,
            "profit_factor": None,
            "max_drawdown_bps": 0.0,
            "gross_profit_bps": 0.0,
            "gross_loss_bps": 0.0,
        }

    retornos_liq = [r - custo_rt_bps for r in retornos_brutos]
    wins = [r for r in retornos_liq if r > 0]
    losses = [r for r in retornos_liq if r < 0]
    bruto_pos = sum(wins)
    bruto_neg = abs(sum(losses))
    pf: Optional[float]
    if bruto_neg > 0:
        pf = round(bruto_pos / bruto_neg, 2)
    elif bruto_pos > 0:
        pf = None
    else:
        pf = 0.0
    acumulado = 0.0
    pico = 0.0
    max_dd = 0.0
    for r in retornos_liq:
        acumulado += r
        if acumulado > pico:
            pico = acumulado
        dd = pico - acumulado
        if dd > max_dd:
            max_dd = dd
    pnl_bruto = sum(retornos_brutos)
    custo_total = trades * custo_rt_bps
    pnl_liq = sum(retornos_liq)
    return {
        "tijolos": total_tijolos,
        "trades": trades,
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(len(wins) / trades * 100.0, 1),
        "pnl_bps": round(pnl_liq, 2),
        "pnl_bruto_bps": round(pnl_bruto, 2),
        "custo_total_bps": round(custo_total, 2),
        "avg_trade_bps": round(pnl_liq / trades, 2),
        "profit_factor": pf,
        "max_drawdown_bps": round(max_dd, 2),
        "gross_profit_bps": round(bruto_pos, 2),
        "gross_loss_bps": round(bruto_neg, 2),
    }


def _score_candidato(c: Dict[str, Any]) -> Tuple[float, float, float, float]:
    pnl = float(c.get("pnl_bps") or 0.0)
    dd = max(10.0, float(c.get("max_drawdown_bps") or 0.0))
    pf = float(c.get("profit_factor") if c.get("profit_factor") is not None else (3.0 if pnl > 0 else 0.0))
    # Retorno ajustado ao drawdown com bonus moderado por PF, evitando escolher o menor tijolo por ruido.
    ratio = pnl / dd
    return (
        1.0 if pnl > 0 else 0.0,
        round(ratio, 3) if pnl > 0 else pnl,
        round(pnl, 2),
        round(min(pf, 5.0), 2),
    )


def _escolher_melhor(
    candidatos: Sequence[Dict[str, Any]],
    custo_rt_bps: float,
) -> Tuple[Optional[Dict[str, Any]], str]:
    if not candidatos:
        return None, "sem candidatos"
    piso_bps = custo_rt_bps * MULT_PISO_ECONOMICO
    economicos = [c for c in candidatos if float(c.get("brick_bps") or 0.0) >= piso_bps - 1e-6]
    pool_base = economicos if economicos else list(candidatos)
    nota_piso = "" if economicos else " (sem brick >= 2.5x custo na grade)"

    com_trades = [c for c in pool_base if int(c.get("trades") or 0) >= MIN_TRADES]
    minimo = MIN_TRADES
    if not com_trades:
        com_trades = [c for c in pool_base if int(c.get("trades") or 0) >= 5]
        minimo = 5
    if not com_trades:
        com_trades = [c for c in pool_base if int(c.get("trades") or 0) >= 3]
        minimo = 3
    if not com_trades:
        validos = [c for c in pool_base if int(c.get("trades") or 0) > 0]
        if not validos:
            return None, "dados insuficientes para fechar trades"
        melhor = max(validos, key=lambda c: (float(c.get("pnl_bps") or -1e9), int(c.get("trades") or 0)))
        return melhor, f"amostra reduzida ({melhor['trades']} trades); liquido apos custo{nota_piso}"

    positivos = [c for c in com_trades if float(c.get("pnl_bps") or 0.0) > 0]
    if positivos:
        melhor = max(positivos, key=_score_candidato)
        return (
            melhor,
            f"melhor retorno liquido/DD entre bricks >= {piso_bps:.1f} bps com >= {minimo} trades{nota_piso}",
        )
    melhor = max(
        com_trades,
        key=lambda c: (
            float(c.get("pnl_bps") or -1e9),
            -float(c.get("max_drawdown_bps") or 0.0),
            float(c.get("win_rate") or 0.0),
        ),
    )
    return (
        melhor,
        f"nenhum brick lucrativo liquido com >= {minimo} trades; escolhido o de menor perda{nota_piso}",
    )


def _iso_utc(ts: Optional[float]) -> Optional[str]:
    if ts is None:
        return None
    return datetime.fromtimestamp(ts, timezone.utc).isoformat()


def otimizar_ativo(
    pasta: str,
    ativo: str,
    brick_atual: float,
    point: float,
    preco_atual: float,
) -> Dict[str, Any]:
    sym = str(ativo).strip().upper()
    ticks = carregar_ticks(pasta, sym)
    segmentos = ticks["segmentos"]
    brick_atual = _parse_brick(brick_atual)
    point = point if point > 0 else PONTOS_POR_ATIVO.get(sym, 0.0)
    tick_ef = tick_negociacao_ativo(sym, point)
    custo_rt = custo_rt_bps_ativo(sym)
    piso_eco_bps = round(custo_rt * MULT_PISO_ECONOMICO, 2)
    preco_ref = float(preco_atual or 0.0)
    if (preco_ref <= 0 or not math.isfinite(preco_ref)) and segmentos:
        preco_ref = float(segmentos[-1][-1][1])
    base_info: Dict[str, Any] = {
        "ativo": sym,
        "point": point,
        "tick_negociacao": tick_ef,
        "custo_rt_bps": custo_rt,
        "brick_min_bps": piso_eco_bps,
        "preco_ref": preco_ref,
        "arquivos": ticks["arquivos"],
        "pontos": ticks["pontos_unicos"],
        "pontos_lidos": ticks["pontos_lidos"],
        "inicio": _iso_utc(ticks["inicio"]),
        "fim": _iso_utc(ticks["fim"]),
        "duracao_h": round((ticks["fim"] - ticks["inicio"]) / 3600.0, 2) if ticks["inicio"] and ticks["fim"] else 0.0,
        "brick_atual": brick_atual,
        "sem_dados": not segmentos,
    }
    if not segmentos:
        return {
            **base_info,
            "brick_sugerido": None,
            "melhor_motivo": "sem pontos de ticks coletados para este ativo",
            "candidatos": [],
            "atual": None,
            "melhor": None,
        }

    candidatos_brick = _gerar_candidatos(sym, brick_atual, preco_ref, tick_ef)
    candidatos: List[Dict[str, Any]] = []
    for brick in candidatos_brick:
        brick_bps = round(brick / preco_ref * 10000.0, 2) if preco_ref > 0 else None
        res = _simular(segmentos, brick, custo_rt_bps=custo_rt)
        abaixo_piso = bool(brick_bps is not None and brick_bps < piso_eco_bps - 1e-6)
        cand = {
            "brick": brick,
            "brick_bps": brick_bps,
            "brick_pts": round(brick / tick_ef, 1) if tick_ef > 0 else None,
            "custo_rt_bps": custo_rt,
            "abaixo_piso": abaixo_piso,
            **res,
            "aprovado": bool((not abaixo_piso) and res.get("trades", 0) >= MIN_TRADES and float(res.get("pnl_bps") or 0.0) > 0),
        }
        candidatos.append(cand)

    melhor, motivo = _escolher_melhor(candidatos, custo_rt)
    if melhor is not None:
        for cand in candidatos:
            cand["recomendado"] = cand is melhor
    atual = None
    if brick_atual > 0:
        atual = next((c for c in candidatos if abs(float(c["brick"]) - brick_atual) <= 1e-9), None)
    if atual is None and brick_atual > 0:
        atual = next((c for c in candidatos if abs(float(c["brick"]) - brick_atual) <= max(1e-9, tick_ef * 0.51)), None)
    return {
        **base_info,
        "brick_sugerido": melhor["brick"] if melhor else None,
        "melhor_motivo": motivo,
        "candidatos": candidatos,
        "atual": atual,
        "melhor": melhor,
    }


def otimizar_renko(
    pasta: str,
    ativos: Iterable[str],
    bricks_atuais: Dict[str, Any],
    points_por_ativo: Optional[Dict[str, Any]] = None,
    precos_atuais: Optional[Dict[str, Any]] = None,
    pasta_rel: str = "dados/caminhos",
) -> Dict[str, Any]:
    """Roda a otimizacao calibrada por ativo (com custos reais round-trip)."""
    points_por_ativo = points_por_ativo or {}
    precos_atuais = precos_atuais or {}
    resultado: Dict[str, Any] = {}
    for ativo in sorted({str(a).strip().upper() for a in ativos if str(a).strip()}):
        brick = _parse_brick(bricks_atuais.get(ativo))
        try:
            point = float(points_por_ativo.get(ativo) or 0.0)
        except (TypeError, ValueError):
            point = 0.0
        try:
            preco = float(precos_atuais.get(ativo) or 0.0)
        except (TypeError, ValueError):
            preco = 0.0
        resultado[ativo] = otimizar_ativo(pasta, ativo, brick, point, preco)
    return {
        "fonte": pasta_rel,
        "metodo": "Renko + MACD 12/26/9 liquido (spread + comissao reais por ativo; piso 2.5x custo)",
        "gerado_em": datetime.now(timezone.utc).isoformat(),
        "ativos": resultado,
    }
