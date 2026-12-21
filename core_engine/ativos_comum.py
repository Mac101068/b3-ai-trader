"""Tabelas de contrato compartilhadas entre o executor e o Giro Renko.

Centralizar evita que o mesmo ativo tenha unidades de contrato ou ponto
diferentes dependendo de qual modulo calculou o PnL.
"""

from typing import Dict

# Unidades do contrato por ativo (usadas para converter variacao de preco em USD).
CONTRATO_UNIDADES: Dict[str, float] = {
    "USTEC": 1.0,
    "US500": 1.0,
    "HK50": 1.0,
    "BTCUSD": 1.0,
    "USDJPY": 100000.0,
    "AUDJPY": 100000.0,
    "CADJPY": 100000.0,
    "NZDJPY": 100000.0,
    "SGDJPY": 100000.0,
    "EURUSD": 100000.0,
    "GBPUSD": 100000.0,
    "XAUUSD": 100.0,
    "USDBRL": 1.0,
    "AUDUSD": 100000.0,
    "USDCHF": 100000.0,
    "AUDCAD": 100000.0,
    "USDCAD": 100000.0,
}

# Tamanho do ponto (tick minimo) por ativo.
POINTS_POR_ATIVO: Dict[str, float] = {
    "USTEC": 0.1,
    "US500": 0.01,
    "USDBRL": 0.0001,
    "BTCUSD": 0.01,
    # Pares com iene: 3 digitos, point 0.001.
    "USDJPY": 0.001,
    "AUDJPY": 0.001,
    "CADJPY": 0.001,
    "NZDJPY": 0.001,
    "SGDJPY": 0.001,
    "HK50": 0.01,
    "XAUUSD": 0.01,
    "EURUSD": 0.00001,
    "GBPUSD": 0.00001,
    "AUDUSD": 0.00001,
    "AUDCAD": 0.00001,
    "USDCAD": 0.00001,
    "USDCHF": 0.00001,
}
