"""Testes do Giro Hedge Renko (filtro MACD, blocos e faixa de exaustao)."""

import pytest
from giro_renko import GiroRenko, _no_ponto


@pytest.mark.parametrize(
    "lado, hist, esperado",
    [
        ("COMPRA", 1.0, True),
        ("COMPRA", -1.0, False),
        ("COMPRA", 0.0, False),
        ("VENDA", -1.0, True),
        ("VENDA", 1.0, False),
        ("VENDA", 0.0, False),
        # Sem o campo, o filtro nao bloqueia.
        ("COMPRA", None, True),
        ("VENDA", None, True),
    ],
)
def test_macd_permite(lado: str, hist, esperado: bool) -> None:
    payload = {} if hist is None else {"direcao_macd": hist}
    assert GiroRenko._macd_permite(lado, payload) is esperado


def test_macd_permite_aceita_valor_texto_e_ignora_lixo() -> None:
    assert GiroRenko._macd_permite("COMPRA", {"direcao_macd": "0.7"}) is True
    assert GiroRenko._macd_permite("COMPRA", {"direcao_macd": "abc"}) is True


def test_no_ponto_arredonda_no_multiplo():
    assert _no_ponto(100.37, 0.01) == pytest.approx(100.37)
    assert _no_ponto(100.374, 0.01) == pytest.approx(100.37)
    assert _no_ponto(100.376, 0.01) == pytest.approx(100.38)
    assert _no_ponto(1.234567891, 0) == pytest.approx(1.23456789)


def test_definir_bloco_valida_entrada() -> None:
    giro = GiroRenko()
    assert giro.definir_bloco("WING27", 50) is True
    assert giro.blocos_custom["WING27"] == 50
    assert giro.definir_bloco("WING27", 0) is False
    assert giro.definir_bloco("", 10) is False
    assert giro.definir_bloco("WING27", "abc") is False


def test_atualizar_faixa_calcula_posicao_relativa() -> None:
    giro = GiroRenko()
    base = 1_000_000.0
    for i, preco in enumerate([100.0, 110.0, 105.0, 90.0]):
        fundo, topo, pos = giro._atualizar_faixa("WING27", preco, base + i * 5)
    assert fundo == pytest.approx(90.0)
    assert topo == pytest.approx(110.0)
    # Preco 90 esta no fundo da faixa.
    assert pos == pytest.approx(0.0)


def test_atualizar_faixa_descarta_amostras_antigas() -> None:
    giro = GiroRenko()
    base = 2_000_000.0
    giro._atualizar_faixa("WING27", 50.0, base)
    # Muito depois da janela (1200s padrao): a amostra antiga sai.
    _, _, pos = giro._atualizar_faixa("WING27", 100.0, base + giro.hedge_faixa_janela_s + 60)
    assert pos == pytest.approx(0.5)  # amplitude zero -> meio da faixa


def test_atualizar_faixa_ignora_preco_invalido() -> None:
    giro = GiroRenko()
    assert giro._atualizar_faixa("WING27", 0.0, 1_000_000.0) == (None, None, None)
