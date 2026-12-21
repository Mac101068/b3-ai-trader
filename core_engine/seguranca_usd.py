"""Regras de trailing stop e break-even em USD por ativo.

Usado pelo MACD/Telemetria (executor) e pelo Giro Hedge (giro_renko).
Os valores padrao sao editaveis na aba Otimizacao e ficam em b3:config:seguranca.
"""

from typing import Any, Dict, Optional

PADRAO_SEGURANCA_USD: Dict[str, float] = {
    "break_even_usd": 5.0,
    "trailing_gatilho_usd": 10.0,
    "trailing_distancia_usd": 5.0,
}


def normalizar_parametros(item: Any) -> Dict[str, float]:
    """Devolve os tres parametros com defaults e nunca negativos."""
    base = dict(PADRAO_SEGURANCA_USD)
    if isinstance(item, dict):
        for chave, padrao in PADRAO_SEGURANCA_USD.items():
            try:
                valor = float(item.get(chave, padrao))
            except (TypeError, ValueError):
                valor = padrao
            if valor != valor or valor < 0:
                valor = padrao
            base[chave] = valor
    if base["trailing_distancia_usd"] <= 0:
        base["trailing_distancia_usd"] = PADRAO_SEGURANCA_USD["trailing_distancia_usd"]
    return base


def calcular_seguranca_usd(
    pnl_atual_usd: float,
    pico_usd: float,
    piso_usd: float,
    params: Any,
    custo_saida_usd: float = 0.0,
) -> Dict[str, Any]:
    """Calcula o piso de lucro em USD que nunca deve ficar abaixo de zero.

    - break_even_usd: ao atingir esse lucro maximo, trava um piso positivo
      (cobre custo de saida e ainda sobra lucro).
    - trailing_gatilho_usd: ao atingir esse lucro maximo, o piso passa a seguir
      o pico a uma distancia de trailing_distancia_usd.
    - acionar=True quando o lucro atual caiu ate o piso; o chamador fecha a
      operacao/cielo no nivel protegido.
    """
    p = normalizar_parametros(params)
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
