"""Testes dos helpers puros do executor (sem Redis nem MT5)."""

import executor
import pytest


def test_bps_desloca_o_preco_em_bps() -> None:
    # 10 bps de 100 = 0.1
    assert executor._bps(100.0, 10.0) == pytest.approx(0.1)
    assert executor._bps(100.0, -10.0) == pytest.approx(-0.1)
    assert executor._bps(0.0, 10.0) == 0.0


def test_e_numero() -> None:
    assert executor._e_numero(1) is True
    assert executor._e_numero(1.5) is True
    assert executor._e_numero("2.5") is True
    assert executor._e_numero("abc") is False
    assert executor._e_numero(None) is False


def test_pct_para_bps() -> None:
    assert executor._pct_para_bps(1.0) == pytest.approx(100.0)
    assert executor._pct_para_bps(0.05) == pytest.approx(5.0)
    assert executor._pct_para_bps(None) is None
    assert executor._pct_para_bps("x") is None


def test_preco_de_entrada_compra_usa_ask_venda_usa_bid() -> None:
    payload = {"ask": 101.0, "bid": 100.0, "last": 100.5}
    assert executor._preco_de_entrada(payload, "COMPRA") == pytest.approx(101.0)
    assert executor._preco_de_entrada(payload, "VENDA") == pytest.approx(100.0)


def test_preco_de_entrada_cai_para_last_sem_book() -> None:
    payload = {"last": 100.5}
    assert executor._preco_de_entrada(payload, "COMPRA") == pytest.approx(100.5)
    assert executor._preco_de_entrada(payload, "VENDA") == pytest.approx(100.5)


def test_preco_de_saida_compra_usa_bid_venda_usa_ask() -> None:
    payload = {"ask": 101.0, "bid": 100.0, "last": 100.5}
    assert executor._preco_de_saida(payload, "COMPRA") == pytest.approx(100.0)
    assert executor._preco_de_saida(payload, "VENDA") == pytest.approx(101.0)


def test_com_slippage_penaliza_os_dois_lados() -> None:
    compra = executor._com_slippage("COMPRA", 100.0)
    venda = executor._com_slippage("VENDA", 100.0)
    assert compra < 100.0 < venda
    assert abs(compra - 100.0) == pytest.approx(abs(venda - 100.0))


def test_arredondar_tick_b3() -> None:
    # WIN: ponto 5 (tick 5) -> multiplos de 5
    assert executor._arredondar_tick_b3("WING27", 102.3) == pytest.approx(100.0)
    assert executor._arredondar_tick_b3("WING27", 103.0) == pytest.approx(105.0)


def test_macd_contrario_bloqueia_lado_oposto_ao_histograma() -> None:
    assert executor.ExecutorSimulado._macd_contrario("COMPRA", {"direcao_macd": -0.5}) is True
    assert executor.ExecutorSimulado._macd_contrario("VENDA", {"direcao_macd": 0.5}) is True
    assert executor.ExecutorSimulado._macd_contrario("COMPRA", {"direcao_macd": 0.5}) is False
    assert executor.ExecutorSimulado._macd_contrario("VENDA", {"direcao_macd": -0.5}) is False
    assert executor.ExecutorSimulado._macd_contrario("COMPRA", {"direcao_macd": 0.0}) is True
    assert executor.ExecutorSimulado._macd_contrario("COMPRA", {}) is False


def test_resolver_lado_execucao_sem_inversao() -> None:
    executor.ATIVOS_INVERTER_SINAL.clear()
    lado, invertido = executor._resolver_lado_execucao("BTCUSD", "COMPRA")
    assert lado == "COMPRA" and invertido is False
    lado, invertido = executor._resolver_lado_execucao("BTCUSD", "VENDA")
    assert lado == "VENDA" and invertido is False


def test_resolver_lado_execucao_com_inversao() -> None:
    executor.ATIVOS_INVERTER_SINAL.add("TESTEINV")
    try:
        lado, invertido = executor._resolver_lado_execucao("TESTEINV", "COMPRA")
        assert lado == "VENDA" and invertido is True
    finally:
        executor.ATIVOS_INVERTER_SINAL.discard("TESTEINV")


def _posicao(lado: str) -> executor.PosicaoSimulada:
    return executor.PosicaoSimulada(
        ativo="BTCUSD",
        lado=lado,
        preco_entrada=100.0,
        stop=80.0,
        alvo=130.0,
        aberto_em="2026-01-01T00:00:00+00:00",
        aberto_monotonic=0.0,
        delta=0.0,
        imbalance=0.0,
        regime=None,
        preco_ultimo=100.0,
        lote=1.0,
    )


def test_pnl_bps_da_posicao_simulada() -> None:
    assert _posicao("COMPRA").pnl_bps(110.0) == pytest.approx(1000.0)  # +10% em bps
    assert _posicao("VENDA").pnl_bps(90.0) == pytest.approx(1000.0)
    assert _posicao("COMPRA").pnl_bps(90.0) == pytest.approx(-1000.0)
    # Preco de entrada zerado nao divide por zero.
    invalida = _posicao("COMPRA")
    invalida.preco_entrada = 0.0
    assert invalida.pnl_bps(110.0) == 0.0
