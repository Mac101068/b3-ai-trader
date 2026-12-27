"""Testes do otimizador Renko (simulacao MACD sobre ticks ja coletados)."""

from otimizador_renko import (
    MIN_TRADES,
    _escolher_melhor,
    _gerar_candidatos,
    _simular,
    grade_bps_ativo,
)


def test_gerar_candidatos_inclui_brick_atual_e_grade_bps() -> None:
    candidatos = _gerar_candidatos("USTEC", brick_atual=2.5, preco_ref=100.0, tick=0.01)
    assert 2.5 in candidatos
    assert candidatos == sorted(candidatos)
    # preco 100, 2 bps (menor da grade do USTEC) = 0.02
    assert 0.02 in candidatos
    assert len(candidatos) == len(grade_bps_ativo("USTEC")) + 1


def test_simular_brick_invalido_devolve_vazio() -> None:
    assert _simular([[(0.0, 100.0), (1.0, 101.0)]], brick=0) == {
        "tijolos": 0,
        "trades": 0,
        "pnl_bps": 0.0,
        "pnl_bruto_bps": 0.0,
        "custo_total_bps": 0.0,
    }


def test_simular_conta_tijolos_na_alta() -> None:
    # 100 -> 105 com brick 1: 5 tijolos de subida
    r = _simular([[(0.0, 100.0), (1.0, 105.0)]], brick=1.0)
    assert r["tijolos"] == 5


def test_simular_conta_tijolos_na_baixa() -> None:
    r = _simular([[(0.0, 100.0), (1.0, 95.0)]], brick=1.0)
    assert r["tijolos"] == 5


def test_simular_segmento_curto_e_ignorado() -> None:
    r = _simular([[(0.0, 100.0)]], brick=1.0)
    assert r["tijolos"] == 0


def test_simular_onda_produz_trades_e_metricas_coerentes() -> None:
    # Onda em torno de 100 para gerar cruzamentos do histograma MACD.
    precos = [(float(i), 100.0 + 6.0 * (1 if (i // 10) % 2 == 0 else -1)) for i in range(200)]
    r = _simular([precos], brick=1.0)
    assert r["trades"] > 0
    # Trades zerados nao contam como win nem loss.
    assert r["wins"] + r["losses"] <= r["trades"]
    assert r["max_drawdown_bps"] >= 0
    assert r["win_rate"] is not None and 0 <= r["win_rate"] <= 100


def _cand(trades: int, pnl: float, wr: float = 50.0, dd: float = 0.0) -> dict:
    return {"trades": trades, "pnl_bps": pnl, "win_rate": wr, "max_drawdown_bps": dd}


def test_escolher_melhor_sem_candidatos() -> None:
    melhor, motivo = _escolher_melhor([], custo_rt_bps=1.0)
    assert melhor is None
    assert "sem candidatos" in motivo


def test_escolher_melhor_prefere_maior_pnl_com_amostra_minima() -> None:
    cands = [_cand(MIN_TRADES, 10.0), _cand(MIN_TRADES + 5, 20.0), _cand(1, 999.0)]
    melhor, _ = _escolher_melhor(cands, custo_rt_bps=1.0)
    assert melhor is not None and melhor["pnl_bps"] == 20.0


def test_escolher_melhor_sem_lucrativos_escolhe_menor_perda() -> None:
    cands = [_cand(MIN_TRADES, -10.0), _cand(MIN_TRADES, -2.0)]
    melhor, motivo = _escolher_melhor(cands, custo_rt_bps=1.0)
    assert melhor is not None and melhor["pnl_bps"] == -2.0
    assert "menor perda" in motivo


def test_escolher_melhor_evita_brick_menor_que_o_piso_de_custo() -> None:
    barato = {**_cand(MIN_TRADES, 50.0), "brick_bps": 1.0}
    economico = {**_cand(MIN_TRADES, 5.0), "brick_bps": 3.0}
    melhor, _ = _escolher_melhor([barato, economico], custo_rt_bps=1.0)
    assert melhor is economico


def test_simular_desconta_o_custo_por_trade() -> None:
    precos = [(float(i), 100.0 + 6.0 * (1 if (i // 10) % 2 == 0 else -1)) for i in range(200)]
    r = _simular([precos], brick=1.0, custo_rt_bps=2.0)
    assert r["custo_total_bps"] == r["trades"] * 2.0
    assert abs(r["pnl_bps"] - (r["pnl_bruto_bps"] - r["custo_total_bps"])) < 0.02
