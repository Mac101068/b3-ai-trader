"""Estrategia TENDENCIA_NOVA: acompanhamento de perna macro do inicio a reversao.

Opera em paralelo ao MACD_ZERO e ao Giro Hedge usando magic proprio no MT5
(20600000). Entra na confirmacao estrutural de inicio de perna pelo ZigZag
(`tendencia_macro`), executa parcial leve para travar risco/comissao e conduz
o restante com stop estrutural movel nos pivos ate a reversao macro.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    from tendencia_macro import _extrair_hlc
except ImportError:
    from core_engine.tendencia_macro import _extrair_hlc


MAGIC_TENDENCIA_NOVA = 20600000


def analisar_estrutura_tendencia(
    velas: Sequence[Any],
    brick: float,
    reversao_bricks: float = 4.0,
    preco_atual: float = 0.0,
) -> Dict[str, Any]:
    """Calcula a estrutura ZigZag completa (topos e fundos recentes) para TENDENCIA_NOVA."""
    serie = _extrair_hlc(velas)
    if preco_atual and preco_atual > 0:
        serie.append((float(preco_atual), float(preco_atual), float(preco_atual)))

    if len(serie) < 5 or brick <= 0:
        return {
            "direcao": "NEUTRO",
            "perna_ativa": "NEUTRO",
            "motivo": "dados_insuficientes",
            "pivos": 0,
            "ultimo_topo": None,
            "topo_anterior": None,
            "ultimo_fundo": None,
            "fundo_anterior": None,
            "limiar_pts": 0.0,
        }

    limiar = float(brick) * max(2.0, float(reversao_bricks))
    pivos: List[Tuple[str, float]] = []

    hi0, lo0, _ = serie[0]
    ext_alto = hi0
    ext_baixo = lo0
    dir_atual: Optional[str] = None

    for hi, lo, _ in serie[1:]:
        if dir_atual is None:
            if hi > ext_alto:
                ext_alto = hi
            if lo < ext_baixo:
                ext_baixo = lo
            if hi - ext_baixo >= limiar and lo >= ext_baixo:
                pivos.append(("FUNDO", ext_baixo))
                dir_atual = "ALTA"
                ext_alto = hi
            elif ext_alto - lo >= limiar and hi <= ext_alto:
                pivos.append(("TOPO", ext_alto))
                dir_atual = "BAIXA"
                ext_baixo = lo
            continue

        if dir_atual == "ALTA":
            if hi > ext_alto:
                ext_alto = hi
            elif ext_alto - lo >= limiar:
                pivos.append(("TOPO", ext_alto))
                dir_atual = "BAIXA"
                ext_baixo = lo
        else:
            if lo < ext_baixo:
                ext_baixo = lo
            elif hi - ext_baixo >= limiar:
                pivos.append(("FUNDO", ext_baixo))
                dir_atual = "ALTA"
                ext_alto = hi

    px_ref = float(preco_atual) if preco_atual and preco_atual > 0 else serie[-1][2]
    topos = [p for tipo, p in pivos if tipo == "TOPO"]
    fundos = [p for tipo, p in pivos if tipo == "FUNDO"]

    ultimo_topo = topos[-1] if topos else None
    topo_ant = topos[-2] if len(topos) >= 2 else None
    ultimo_fundo = fundos[-1] if fundos else None
    fundo_ant = fundos[-2] if len(fundos) >= 2 else None

    direcao = "NEUTRO"
    motivo = "lateral_sem_rompimento"

    if dir_atual == "BAIXA":
        if ultimo_fundo is not None and px_ref < ultimo_fundo:
            direcao = "BAIXA"
            motivo = "perna_baixa_rompida"
        elif ultimo_topo is not None and topo_ant is not None and ultimo_topo < topo_ant:
            direcao = "BAIXA"
            motivo = "topos_descendentes"
        elif ultimo_topo is not None and (ultimo_topo - px_ref) >= limiar:
            direcao = "BAIXA"
            motivo = "reversao_perna_baixa"
    elif dir_atual == "ALTA":
        if ultimo_topo is not None and px_ref > ultimo_topo:
            direcao = "ALTA"
            motivo = "perna_alta_rompida"
        elif ultimo_fundo is not None and fundo_ant is not None and ultimo_fundo > fundo_ant:
            direcao = "ALTA"
            motivo = "fundos_ascendentes"
        elif ultimo_fundo is not None and (px_ref - ultimo_fundo) >= limiar:
            direcao = "ALTA"
            motivo = "reversao_perna_alta"

    return {
        "direcao": direcao,
        "perna_ativa": dir_atual or "NEUTRO",
        "motivo": motivo,
        "pivos": len(pivos),
        "ultimo_topo": round(ultimo_topo, 6) if ultimo_topo is not None else None,
        "topo_anterior": round(topo_ant, 6) if topo_ant is not None else None,
        "ultimo_fundo": round(ultimo_fundo, 6) if ultimo_fundo is not None else None,
        "fundo_anterior": round(fundo_ant, 6) if fundo_ant is not None else None,
        "limiar_pts": round(limiar, 6),
    }


def calcular_stop_estrutural(
    lado: str,
    preco_entrada: float,
    brick: float,
    estrutura: Dict[str, Any],
    margem_bricks: float = 1.0,
    min_bricks: float = 2.0,
    max_bricks: float = 15.0,
) -> float:
    """Calcula o stop inicial ancorado no ultimo pivo estrutural do ZigZag."""
    lado_u = str(lado or "").strip().upper()
    px = float(preco_entrada)
    bk = max(1e-9, float(brick))
    margem = max(0.0, float(margem_bricks)) * bk
    dist_min = max(0.5, float(min_bricks)) * bk
    dist_max = max(dist_min, float(max_bricks)) * bk

    if lado_u == "COMPRA":
        pivo = estrutura.get("ultimo_fundo")
        stop_bruto = (float(pivo) - margem) if pivo is not None else (px - dist_max)
        stop_bruto = min(stop_bruto, px - dist_min)
        stop_bruto = max(stop_bruto, px - dist_max)
        return stop_bruto

    pivo = estrutura.get("ultimo_topo")
    stop_bruto = (float(pivo) + margem) if pivo is not None else (px + dist_max)
    stop_bruto = max(stop_bruto, px + dist_min)
    stop_bruto = min(stop_bruto, px + dist_max)
    return stop_bruto


def atualizar_trailing_estrutural(
    lado: str,
    stop_atual: float,
    preco_atual: float,
    brick: float,
    estrutura: Dict[str, Any],
    margem_bricks: float = 1.0,
) -> Optional[float]:
    """Avanca o stop apenas a favor quando um novo pivo estrutural e formado."""
    lado_u = str(lado or "").strip().upper()
    bk = max(1e-9, float(brick))
    margem = max(0.0, float(margem_bricks)) * bk
    min_gap = 0.5 * bk

    if lado_u == "COMPRA":
        pivo = estrutura.get("ultimo_fundo")
        if pivo is None:
            return None
        candidato = float(pivo) - margem
        if candidato > float(stop_atual) + 1e-9 and candidato < float(preco_atual) - min_gap:
            return candidato
        return None

    pivo = estrutura.get("ultimo_topo")
    if pivo is None:
        return None
    candidato = float(pivo) + margem
    if (float(stop_atual) <= 0 or candidato < float(stop_atual) - 1e-9) and candidato > float(preco_atual) + min_gap:
        return candidato
    return None


def identificador_perna(direcao: str, estrutura: Dict[str, Any]) -> str:
    """Gera um ID unico da perna estrutural atual para evitar reentradas repetidas."""
    d = str(direcao or "NEUTRO").strip().upper()
    if d == "ALTA":
        ancora = estrutura.get("ultimo_fundo") or estrutura.get("ultimo_topo") or 0.0
    elif d == "BAIXA":
        ancora = estrutura.get("ultimo_topo") or estrutura.get("ultimo_fundo") or 0.0
    else:
        ancora = 0.0
    return f"{d}:{round(float(ancora), 6)}"


def confirmar_reversao_por_exaustao(
    exaustao: Optional[Dict[str, Any]],
    preco_atual: float,
    brick: float,
    reversao_bricks: float = 2.0,
) -> Optional[Dict[str, Any]]:
    """Confirma inicio de reversao quando ha exaustao + deslocamento de `reversao_bricks * brick`."""
    if not isinstance(exaustao, dict):
        return None
    lado = str(exaustao.get("lado") or "").strip().upper()
    try:
        px_ex = float(exaustao.get("preco") or 0.0)
        px_at = float(preco_atual or 0.0)
        bk = float(brick or 0.0)
    except (TypeError, ValueError):
        return None
    if px_ex <= 0 or px_at <= 0 or bk <= 0:
        return None
    limiar = max(0.5, float(reversao_bricks)) * bk
    if lado == "COMPRA" and (px_at - px_ex) >= limiar:
        return {"direcao": "ALTA", "motivo": "exaustao_reversao_alta", "ancora": px_ex}
    if lado == "VENDA" and (px_ex - px_at) >= limiar:
        return {"direcao": "BAIXA", "motivo": "exaustao_reversao_baixa", "ancora": px_ex}
    return None
