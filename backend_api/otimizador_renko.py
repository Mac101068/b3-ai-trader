"""Otimizador do bloco Renko para a estrategia MACD usando ticks ja coletados.

Le os pontos de preco dos arquivos de caminhos (``dados/caminhos`` ou
``dados/caminhos_b3``). Nao usa velas de 1 minuto: monta uma serie de ticks
em ordem cronologica, constroi tijolos Renko para cada tamanho de bloco
candidato e roda o MACD classico 12/26/9 no fechamento dos tijolos.

Cada candidato gera trades na cruzada do histograma MACD pela linha zero
(compra quando cruza para positivo, vende quando cruza para negativo) e e
avaliado por PnL em bps, taxa de acerto, fator de lucro e drawdown.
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

# Grade em bps do preco; o brick operacional atual sempre entra na grade.
CANDIDATOS_BPS: Tuple[float, ...] = (1.5, 2.5, 4.0, 6.0, 8.0, 12.0, 16.0, 24.0)
GAP_RESET_S = 300.0
MIN_TRADES = 5
MACD_FAST = 12.0
MACD_SLOW = 26.0
MACD_SIGNAL = 9.0
MACD_WARMUP = 5

_RE_ABERTO = re.compile(r'"aberto_em"\s*:\s*"([^"]+)"')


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
    """Monta a serie cronologica de ticks usando as janelas ja coletadas.

    As janelas se sobrepoem; para nao repetir o mesmo trecho de mercado,
    cada arquivo so acrescenta os pontos posteriores ao ultimo timestamp
    ja incorporado. Assim a serie segue a linha do tempo sem duplicar ticks.
    """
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


def _gerar_candidatos(brick_atual: float, preco_ref: float, point: float) -> List[float]:
    valores = set()
    if brick_atual > 0:
        valores.add(round(brick_atual, 8))
    for bps in CANDIDATOS_BPS:
        bruto = preco_ref * bps / 10000.0
        if point > 0:
            bruto = max(point, round(bruto / point) * point)
        if bruto > 0:
            valores.add(round(bruto, 8))
    return sorted(valores)


def _simular(segmentos: Sequence[Sequence[Tuple[float, float]]], brick: float) -> Dict[str, Any]:
    """Constroi tijolos Renko e roda MACD 12/26/9 sobre os fechamentos."""
    if brick <= 0:
        return {"tijolos": 0, "trades": 0, "pnl_bps": 0.0}
    alfa_f = 2.0 / (MACD_FAST + 1.0)
    alfa_l = 2.0 / (MACD_SLOW + 1.0)
    alfa_s = 2.0 / (MACD_SIGNAL + 1.0)

    retornos: List[float] = []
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
                        retornos.append((entrada - preco_tijolo) / entrada * 10000.0)
                    if posicao != 1:
                        posicao = 1
                        entrada = preco_tijolo
                elif hist_ant >= 0.0 > hist:
                    if posicao == 1:
                        retornos.append((preco_tijolo - entrada) / entrada * 10000.0)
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
            retornos.append((segmento[-1][1] - entrada) / entrada * 10000.0)
        elif posicao == -1:
            retornos.append((entrada - segmento[-1][1]) / entrada * 10000.0)

    trades = len(retornos)
    if trades == 0:
        return {
            "tijolos": total_tijolos,
            "trades": 0,
            "wins": 0,
            "losses": 0,
            "win_rate": None,
            "pnl_bps": 0.0,
            "avg_trade_bps": None,
            "profit_factor": None,
            "max_drawdown_bps": 0.0,
            "gross_profit_bps": 0.0,
            "gross_loss_bps": 0.0,
        }

    wins = [r for r in retornos if r > 0]
    losses = [r for r in retornos if r < 0]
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
    for r in retornos:
        acumulado += r
        if acumulado > pico:
            pico = acumulado
        dd = pico - acumulado
        if dd > max_dd:
            max_dd = dd
    return {
        "tijolos": total_tijolos,
        "trades": trades,
        "wins": len(wins),
        "losses": len(losses),
        "win_rate": round(len(wins) / trades * 100.0, 1),
        "pnl_bps": round(sum(retornos), 2),
        "avg_trade_bps": round(sum(retornos) / trades, 2),
        "profit_factor": pf,
        "max_drawdown_bps": round(max_dd, 2),
        "gross_profit_bps": round(bruto_pos, 2),
        "gross_loss_bps": round(bruto_neg, 2),
    }


def _escolher_melhor(candidatos: Sequence[Dict[str, Any]]) -> Tuple[Optional[Dict[str, Any]], str]:
    if not candidatos:
        return None, "sem candidatos"
    com_trades = [c for c in candidatos if int(c.get("trades") or 0) >= MIN_TRADES]
    if not com_trades:
        com_trades = [c for c in candidatos if int(c.get("trades") or 0) >= 3]
        minimo = 3
    else:
        minimo = MIN_TRADES
    if not com_trades:
        validos = [c for c in candidatos if int(c.get("trades") or 0) > 0]
        if not validos:
            return None, "dados insuficientes para fechar trades"
        melhor = max(validos, key=lambda c: (int(c.get("trades") or 0), float(c.get("pnl_bps") or 0.0)))
        return melhor, f"poucos trades; escolhido o de maior amostra ({melhor['trades']})"
    positivos = [c for c in com_trades if float(c.get("pnl_bps") or 0.0) > 0]
    if positivos:
        melhor = max(
            positivos,
            key=lambda c: (
                float(c.get("pnl_bps") or 0.0),
                float(c.get("win_rate") or 0.0),
                -float(c.get("max_drawdown_bps") or 0.0),
            ),
        )
        return melhor, f"maior PnL em bps entre bricks com pelo menos {minimo} trades"
    melhor = max(
        com_trades,
        key=lambda c: (
            float(c.get("pnl_bps") or -1e9),
            float(c.get("win_rate") or 0.0),
            -float(c.get("max_drawdown_bps") or 0.0),
        ),
    )
    return melhor, f"nenhum candidato lucrativo com >= {minimo} trades; escolhido o de menor perda"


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
    preco_ref = float(preco_atual or 0.0)
    if (preco_ref <= 0 or not math.isfinite(preco_ref)) and segmentos:
        preco_ref = float(segmentos[-1][-1][1])
    base_info: Dict[str, Any] = {
        "ativo": sym,
        "point": point,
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

    candidatos_brick = _gerar_candidatos(brick_atual, preco_ref, point)
    candidatos: List[Dict[str, Any]] = []
    for brick in candidatos_brick:
        res = _simular(segmentos, brick)
        cand = {
            "brick": brick,
            "brick_bps": round(brick / preco_ref * 10000.0, 2) if preco_ref > 0 else None,
            "brick_pts": round(brick / point, 1) if point > 0 else None,
            **res,
            "aprovado": bool(res.get("trades", 0) >= MIN_TRADES and float(res.get("pnl_bps") or 0.0) > 0),
        }
        candidatos.append(cand)

    melhor, motivo = _escolher_melhor(candidatos)
    if melhor is not None:
        for cand in candidatos:
            cand["recomendado"] = cand is melhor
    atual = None
    if brick_atual > 0:
        atual = next((c for c in candidatos if abs(float(c["brick"]) - brick_atual) <= 1e-9), None)
    if atual is None and brick_atual > 0:
        atual = next((c for c in candidatos if abs(float(c["brick"]) - brick_atual) <= max(1e-9, point * 0.51)), None)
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
    """Roda a otimizacao para todos os ativos solicitados."""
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
        "metodo": "Renko + MACD 12/26/9 no fechamento dos tijolos (ticks coletados; sem velas M1)",
        "gerado_em": datetime.now(timezone.utc).isoformat(),
        "ativos": resultado,
    }
