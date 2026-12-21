"""Testes das regras de break-even e trailing em USD."""

import pytest
from seguranca_usd import PADRAO_SEGURANCA_USD, calcular_seguranca_usd, normalizar_parametros


def test_normalizar_usa_padroes_quando_item_invalido() -> None:
    assert normalizar_parametros(None) == PADRAO_SEGURANCA_USD
    assert normalizar_parametros("lixo") == PADRAO_SEGURANCA_USD


def test_normalizar_nunca_devolve_negativo_e_corrige_distancia_zero() -> None:
    p = normalizar_parametros(
        {"break_even_usd": -1, "trailing_gatilho_usd": "abc", "trailing_distancia_usd": 0}
    )
    assert p["break_even_usd"] >= 0
    assert p["trailing_gatilho_usd"] >= 0
    assert p["trailing_distancia_usd"] > 0


def test_nada_aciona_antes_do_gatilho() -> None:
    r = calcular_seguranca_usd(pnl_atual_usd=1.0, pico_usd=3.0, piso_usd=0.0, params=None)
    assert r["acionar"] is False
    assert r["piso_usd"] == 0.0
    assert r["motivo"] is None


def test_break_even_trava_piso_positivo() -> None:
    params = {"break_even_usd": 5.0, "trailing_gatilho_usd": 10.0, "trailing_distancia_usd": 5.0}
    r = calcular_seguranca_usd(pnl_atual_usd=6.0, pico_usd=6.0, piso_usd=0.0, params=params)
    assert r["piso_usd"] > 0
    assert r["motivo"] == "breakeven"
    assert r["acionar"] is False


def test_trailing_acompanha_o_pico() -> None:
    params = {"break_even_usd": 5.0, "trailing_gatilho_usd": 10.0, "trailing_distancia_usd": 5.0}
    r = calcular_seguranca_usd(pnl_atual_usd=12.0, pico_usd=14.0, piso_usd=0.0, params=params)
    assert r["motivo"] == "trailing"
    assert r["piso_usd"] == pytest.approx(9.0, abs=1e-6)
    assert r["acionar"] is False


def test_aciona_quando_pnl_cai_ao_piso() -> None:
    params = {"break_even_usd": 5.0, "trailing_gatilho_usd": 10.0, "trailing_distancia_usd": 5.0}
    # pico 14 trava piso 9; pnl atual em 8,9 deve acionar
    r = calcular_seguranca_usd(pnl_atual_usd=8.9, pico_usd=14.0, piso_usd=9.0, params=params)
    assert r["acionar"] is True


def test_piso_nunca_passa_do_pico_menos_custo() -> None:
    params = {"break_even_usd": 5.0, "trailing_gatilho_usd": 1.0, "trailing_distancia_usd": 100.0}
    r = calcular_seguranca_usd(
        pnl_atual_usd=10.0, pico_usd=10.0, piso_usd=0.0, params=params, custo_saida_usd=2.0
    )
    assert r["piso_usd"] <= 10.0 - 2.0 + 1e-9
