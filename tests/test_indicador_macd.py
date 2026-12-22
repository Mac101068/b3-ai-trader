"""Testes do calculador MACD reutilizavel (core_engine/indicadores/macd.py).

Cobre: warmup (pronto), lado por tendencia, deadzone de tick, expiracao por
idade da amostra, serializacao/restauracao, contagem de viradas e equivalencia
com a funcao stateless usada em backtest.
"""

import math

from indicadores.macd import MACDCalculator, MACDParams, macd_fechamentos


def _alimenta(calc: MACDCalculator, precos, ts0: float = 1_000.0) -> None:
    for i, preco in enumerate(precos):
        calc.atualizar(preco, ts0 + i)


def test_fechamentos_vazio_e_plano() -> None:
    assert macd_fechamentos([]) == {"macd": 0.0, "sinal": 0.0, "hist": 0.0}
    plano = macd_fechamentos([100.0] * 80)
    assert abs(plano["hist"]) < 1e-6
    assert abs(plano["macd"]) < 1e-6


def test_tendencia_alta_vira_lado_compra() -> None:
    # Crescimento exponencial: fast acima de slow com histograma positivo sustentado.
    calc = MACDCalculator(MACDParams(min_amostras=20))
    precos = [100.0 * (1.0015 ** i) for i in range(120)]
    _alimenta(calc, precos)
    assert calc.pronto
    assert calc.macd > 0.0
    assert calc.lado == 1
    assert calc.hist > 0.0
    assert calc.snapshot()["lado"] == 1


def test_tendencia_baixa_vira_lado_venda() -> None:
    calc = MACDCalculator(MACDParams(min_amostras=20))
    precos = [100.0 * (0.9985 ** i) for i in range(120)]
    _alimenta(calc, precos)
    assert calc.pronto
    assert calc.macd < 0.0
    assert calc.lado == -1
    assert calc.hist < 0.0


def test_lado_fica_indefinido_antes_do_warmup() -> None:
    calc = MACDCalculator(MACDParams(min_amostras=30))
    _alimenta(calc, [100.0 + i * 0.01 for i in range(10)])
    assert not calc.pronto
    assert calc.lado == 0
    assert calc.snapshot()["pronto"] is False


def test_deadzone_ignora_variacao_minima() -> None:
    calc = MACDCalculator(MACDParams(min_amostras=1, deadzone_bps=5.0))
    calc.atualizar(100.0, 1.0)
    antes = calc.n
    # ~0,1 bps, abaixo dos 5 bps de deadzone.
    calc.atualizar(100.001, 2.0)
    assert calc.n == antes
    # Variacao acima da deadzone atualiza.
    calc.atualizar(100.5, 3.0)
    assert calc.n == antes + 1


def test_expira_pela_idade_da_amostra() -> None:
    calc = MACDCalculator(MACDParams(min_amostras=1, max_age_s=10.0))
    calc.atualizar(100.0, 0.0)
    assert calc.valido(agora=5.0) is True
    assert calc.valido(agora=20.0) is False


def test_serializacao_restaura_evolucao() -> None:
    calc1 = MACDCalculator(MACDParams(min_amostras=1))
    _alimenta(calc1, [100.0 + i * 0.02 for i in range(25)])
    estado = calc1.to_state()
    calc2 = MACDCalculator.from_state(estado)
    assert calc2.n == calc1.n
    assert abs(calc2.macd - calc1.macd) < 1e-12
    assert abs(calc2.hist - calc1.hist) < 1e-12
    calc1.atualizar(102.0, 26.0)
    calc2.atualizar(102.0, 26.0)
    assert abs(calc2.macd - calc1.macd) < 1e-12
    assert abs(calc2.hist - calc1.hist) < 1e-12
    assert calc2.viradas == calc1.viradas


def test_viradas_sao_contadas_em_oscilacao() -> None:
    calc = MACDCalculator(MACDParams(min_amostras=1, deadzone_bps=0.0))
    precos = []
    for _ in range(6):
        precos += [100.0 + i * 0.1 for i in range(12)]
        precos += [111.0 - i * 0.1 for i in range(12)]
    _alimenta(calc, precos)
    assert calc.viradas >= 2


def test_incremental_concorda_com_fechamentos_estatico() -> None:
    closes = [100.0 + math.sin(i / 5.0) * 0.5 + i * 0.01 for i in range(140)]
    estatico = macd_fechamentos(closes)
    calc = MACDCalculator(MACDParams(min_amostras=1, deadzone_bps=0.0))
    _alimenta(calc, closes)
    assert abs(calc.macd - estatico["macd"]) < 1e-2
    assert abs(calc.hist - estatico["hist"]) < 1e-2
    assert abs(calc.sinal - estatico["sinal"]) < 1e-2
