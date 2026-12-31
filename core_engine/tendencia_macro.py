"""Filtro de tendencia macro por Pernas Maiores (ZigZag em multiplos de brick).

Detecta topos e fundos relevantes com reversao minima de `reversao_bricks * brick`
sobre as velas M1 (ou serie de precos), evitando entradas contra pernas maiores.
"""

from __future__ import annotations

from typing import Any, Dict, List, Optional, Sequence, Tuple


def _extrair_hlc(velas: Sequence[Any]) -> List[Tuple[float, float, float]]:
    """Extrai (high, low, close) de velas M1 em diversos formatos ou floats."""
    out: List[Tuple[float, float, float]] = []
    for item in velas or []:
        if isinstance(item, dict):
            c = item.get("close", item.get("c", item.get("last", item.get("preco"))))
            h = item.get("high", item.get("h", c))
            l = item.get("low", item.get("l", c))
            try:
                fc = float(c)
                fh = float(h if h is not None else fc)
                fl = float(l if l is not None else fc)
                if fc > 0 and fh > 0 and fl > 0:
                    out.append((max(fh, fl, fc), min(fh, fl, fc), fc))
            except (TypeError, ValueError):
                continue
        else:
            try:
                fv = float(item)
                if fv > 0:
                    out.append((fv, fv, fv))
            except (TypeError, ValueError):
                continue
    return out


def calcular_tendencia_perna_maior(
    velas: Sequence[Any],
    brick: float,
    reversao_bricks: float = 4.0,
    preco_atual: float = 0.0,
) -> Dict[str, Any]:
    """Calcula a tendencia macro por ZigZag (reversao minima = reversao_bricks * brick).

    Retorna dict com `direcao` ('ALTA', 'BAIXA' ou 'NEUTRO') e os ultimos pivos.
    """
    serie = _extrair_hlc(velas)
    if preco_atual and preco_atual > 0:
        serie.append((float(preco_atual), float(preco_atual), float(preco_atual)))

    if len(serie) < 5 or brick <= 0:
        return {"direcao": "NEUTRO", "motivo": "dados_insuficientes", "pivos": 0}

    limiar = float(brick) * max(2.0, float(reversao_bricks))
    pivos: List[Tuple[str, float]] = []  # ('TOPO'|'FUNDO', preco)

    # Inicializa direcao pelos primeiros extremos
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
        else:  # BAIXA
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
        # Perna atual e de baixa: confirma tendencia se rompeu fundo, fez topos descendentes ou reverteu >= limiar do topo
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
        # Perna atual e de alta: confirma tendencia se rompeu topo, fez fundos ascendentes ou reverteu >= limiar do fundo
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
        "ultimo_topo": round(ultimo_topo, 5) if ultimo_topo is not None else None,
        "ultimo_fundo": round(ultimo_fundo, 5) if ultimo_fundo is not None else None,
        "limiar_pts": round(limiar, 5),
    }


def tendencia_permite_lado(direcao: str, lado: str) -> bool:
    """Retorna False quando a tendencia macro e claramente contraria ao lado desejado."""
    d = str(direcao or "").strip().upper()
    l = str(lado or "").strip().upper()
    if d == "ALTA" and l == "VENDA":
        return False
    if d == "BAIXA" and l == "COMPRA":
        return False
    return True
