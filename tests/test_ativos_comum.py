"""Regressao: as tabelas compartilhadas mantem os valores que executor e giro usavam."""

from ativos_comum import CONTRATO_UNIDADES, POINTS_POR_ATIVO

# Valores que estavam definidos em core_engine/executor.py antes da extracao.
ESPERADO_EXECUTOR = {
    "USTEC": 0.1,
    "US500": 0.01,
    "USDBRL": 0.0001,
    "BTCUSD": 0.01,
    "USDJPY": 0.001,
    "AUDJPY": 0.001,
    "CADJPY": 0.001,
    "NZDJPY": 0.001,
    "SGDJPY": 0.001,
}

# Valores que estavam definidos em core_engine/giro_renko.py antes da extracao.
ESPERADO_GIRO = {
    "USTEC": 0.01,
    "US500": 0.01,
    "HK50": 0.01,
    "USDBRL": 0.0001,
    "BTCUSD": 0.01,
    "XAUUSD": 0.01,
    "USDJPY": 0.001,
    "EURUSD": 0.00001,
    "GBPUSD": 0.00001,
    "AUDUSD": 0.00001,
    "AUDCAD": 0.00001,
    "USDCAD": 0.00001,
    "USDCHF": 0.00001,
}


def test_pares_forex_mantem_valores_do_giro() -> None:
    for ativo, valor in ESPERADO_GIRO.items():
        if ativo == "USTEC":
            continue  # divergia entre os modulos; ver o teste abaixo
        assert POINTS_POR_ATIVO[ativo] == valor, ativo


def test_ustec_usa_o_ponto_do_executor() -> None:
    # O executor usava 0.1 e o giro 0.01. A tabela unica guarda 0.1, o valor do
    # executor (que envia ordens ao MT5). O giro ainda pode receber o ponto real
    # do payload do MT5, que tem precedencia.
    assert POINTS_POR_ATIVO["USTEC"] == ESPERADO_EXECUTOR["USTEC"]


def test_contrato_unidades_consistente() -> None:
    assert CONTRATO_UNIDADES["EURUSD"] == 100000.0
    assert CONTRATO_UNIDADES["XAUUSD"] == 100.0
    assert CONTRATO_UNIDADES["BTCUSD"] == 1.0


def test_modulos_importam_a_mesma_referencia() -> None:
    import executor
    import giro_renko

    assert executor.CONTRATO_UNIDADES is giro_renko.CONTRATO_UNIDADES
    assert executor.POINTS_POR_ATIVO is giro_renko.POINTS_POR_ATIVO
