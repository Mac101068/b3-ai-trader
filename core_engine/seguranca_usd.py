"""Regras de trailing stop e break-even financeiro por ativo (USD no Forex, BRL na B3).

Usado pelo MACD/Telemetria (executor) e pelo Giro Hedge (giro_renko).
Os valores padrao calibrados por ativo sao auto-persistidos em b3:config:seguranca
ao carregar a aba Otimizacao e podem ser customizados pelo operador.
"""

from typing import Any, Dict, Optional

PADRAO_SEGURANCA_USD: Dict[str, float] = {
    "break_even_usd": 5.0,
    "trailing_gatilho_usd": 10.0,
    "trailing_distancia_usd": 4.0,
}

# Defaults calibrados por caracteristica real (volatilidade, tick, valor/ponto e lote tipico)
# + auditoria de 3.052 trades (BE antecipado na 1a parcial + trailing/stop mais curtos).
PADRAO_SEGURANCA_POR_ATIVO: Dict[str, Dict[str, float]] = {
    # Ouro (lote tipico 0.01 -> ~US$ 1/pt; MFE mediano ~3 pts; BE em +1.5 pts)
    "XAUUSD": {"break_even_usd": 1.5, "trailing_gatilho_usd": 3.5, "trailing_distancia_usd": 1.2},
    # Indices EUA (USTEC 0.10 -> US$ 0.10/pt -> BE +10 pts, TS +25 pts, dist 8 pts)
    "USTEC":  {"break_even_usd": 1.0, "trailing_gatilho_usd": 2.5, "trailing_distancia_usd": 0.8},
    "US500":  {"break_even_usd": 1.5, "trailing_gatilho_usd": 3.0, "trailing_distancia_usd": 1.0},
    # Cripto (BTCUSD 0.01 -> US$ 0.01/US$ 1 -> BE +100 pts, TS +250 pts, dist 90 pts)
    "BTCUSD": {"break_even_usd": 1.0, "trailing_gatilho_usd": 2.5, "trailing_distancia_usd": 0.9},
    # Forex majors/crosses (0.06-0.14 lot -> trava lucro antes da reversao)
    "EURUSD": {"break_even_usd": 2.5, "trailing_gatilho_usd": 5.0, "trailing_distancia_usd": 2.0},
    "GBPUSD": {"break_even_usd": 2.5, "trailing_gatilho_usd": 5.0, "trailing_distancia_usd": 2.0},
    "AUDUSD": {"break_even_usd": 2.5, "trailing_gatilho_usd": 5.0, "trailing_distancia_usd": 2.0},
    "AUDCAD": {"break_even_usd": 2.5, "trailing_gatilho_usd": 5.0, "trailing_distancia_usd": 2.0},
    "USDCAD": {"break_even_usd": 2.5, "trailing_gatilho_usd": 5.0, "trailing_distancia_usd": 2.0},
    "USDCHF": {"break_even_usd": 2.5, "trailing_gatilho_usd": 5.0, "trailing_distancia_usd": 2.0},
    "USDJPY": {"break_even_usd": 2.5, "trailing_gatilho_usd": 5.0, "trailing_distancia_usd": 2.0},
    # B3 (em BRL / R$): WIN 1 ctr = R$ 0,20/pt (60/125/45 pts); WDO 1 ctr = R$ 10/pt (2/4/1.5 pts)
    "WIN":    {"break_even_usd": 12.0, "trailing_gatilho_usd": 25.0, "trailing_distancia_usd": 9.0},
    "WDO":    {"break_even_usd": 20.0, "trailing_gatilho_usd": 40.0, "trailing_distancia_usd": 15.0},
}


def padrao_para_ativo(ativo: Optional[str] = None) -> Dict[str, float]:
    """Devolve os valores padrao calibrados para o ativo informado."""
    sym = str(ativo or "").strip().upper()
    if sym in PADRAO_SEGURANCA_POR_ATIVO:
        return dict(PADRAO_SEGURANCA_POR_ATIVO[sym])
    if sym.startswith(("WIN", "IND")):
        return dict(PADRAO_SEGURANCA_POR_ATIVO["WIN"])
    if sym.startswith(("WDO", "DOL")):
        return dict(PADRAO_SEGURANCA_POR_ATIVO["WDO"])
    return dict(PADRAO_SEGURANCA_USD)


def normalizar_parametros(item: Any, ativo: Optional[str] = None) -> Dict[str, float]:
    """Devolve os tres parametros com defaults calibrados por ativo e nunca negativos."""
    padrao_base = padrao_para_ativo(ativo)
    base = dict(padrao_base)
    if isinstance(item, dict):
        for chave, padrao in padrao_base.items():
            try:
                valor = float(item.get(chave, padrao))
            except (TypeError, ValueError):
                valor = padrao
            if valor != valor or valor < 0:
                valor = padrao
            base[chave] = valor
    if base["trailing_distancia_usd"] <= 0:
        base["trailing_distancia_usd"] = padrao_base["trailing_distancia_usd"]
    if base["trailing_gatilho_usd"] > 0 and base["trailing_distancia_usd"] > base["trailing_gatilho_usd"]:
        base["trailing_distancia_usd"] = base["trailing_gatilho_usd"]
    return base


def calcular_seguranca_usd(
    pnl_atual_usd: float,
    pico_usd: float,
    piso_usd: float,
    params: Any,
    custo_saida_usd: float = 0.0,
    ativo: Optional[str] = None,
) -> Dict[str, Any]:
    """Calcula o piso de lucro que nunca deve ficar abaixo de zero apos o gatilho.

    - break_even_usd: ao atingir esse lucro maximo, trava um piso positivo
      (cobre custo de saida e ainda sobra lucro).
    - trailing_gatilho_usd: ao atingir esse lucro maximo, o piso passa a seguir
      o pico a uma distancia de trailing_distancia_usd.
    - acionar=True quando o lucro atual caiu ate o piso; o chamador fecha a
      operacao/ciclo no nivel protegido.
    """
    p = normalizar_parametros(params, ativo=ativo)
    be = p["break_even_usd"]
    gatilho = p["trailing_gatilho_usd"]
    distancia = p["trailing_distancia_usd"]
    custo = max(0.0, float(custo_saida_usd or 0.0))

    pnl = float(pnl_atual_usd or 0.0)
    pico = max(float(pico_usd or 0.0), pnl)
    piso = max(0.0, float(piso_usd or 0.0))

    atingiu_be = be > 0.0 and pico >= be
    atingiu_ts = gatilho > 0.0 and distancia > 0.0 and pico >= gatilho
    motivo: Optional[str] = None
    piso_min = max(0.25, custo * 2.0)

    if atingiu_be or atingiu_ts:
        teto = pico - custo
        if teto > 0.0:
            alvo = piso_min
            if atingiu_ts:
                alvo = max(alvo, pico - distancia)
            # Nunca trava acima do pico menos o custo de saida.
            alvo = min(alvo, teto)
            if alvo > piso + 1e-9:
                piso = alvo
                if atingiu_ts and alvo > piso_min + 1e-9:
                    motivo = "trailing"
                else:
                    motivo = "breakeven"

    acionar = bool(piso > 0.0 and pnl <= piso + 1e-9)
    return {
        "pico_usd": round(pico, 4),
        "piso_usd": round(piso, 4),
        "motivo": motivo,
        "acionar": acionar,
        "be_usd": be,
        "trailing_gatilho_usd": gatilho,
        "trailing_distancia_usd": distancia,
        "piso_min_usd": round(piso_min, 4),
    }
