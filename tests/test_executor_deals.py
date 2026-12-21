"""Testes dos helpers de leitura do MT5 extraidos de _ler_mt5."""

from types import SimpleNamespace

import executor
from executor import ExecutorSimulado


def _deal(**kw):
    base = {
        "type": 1, "entry": 1, "time": 1000.0, "profit": 0.0,
        "commission": 0.0, "swap": 0.0, "position_id": 1,
        "magic": 0, "comment": "", "symbol": "BTCUSD",
        "ticket": 1, "volume": 0.5, "price": 101.0,
    }
    base.update(kw)
    return SimpleNamespace(**base)


def test_classificar_origem_posicao() -> None:
    c = ExecutorSimulado._classificar_origem_posicao
    assert c("WING27", 20500001, "") == "GIRO"
    assert c("WING27", 1, "GiroHedge") == "GIRO"
    assert c("BTCUSD", 20260554, "") == "MACD"
    assert c("WING27", 1234, "") == "TELEMETRIA"
    assert c("WING27", 0, "") == "MANUAL"


def test_classificar_origem_deal_usa_abertura() -> None:
    c = ExecutorSimulado._classificar_origem_deal
    # Deal sem magic, mas a abertura da posicao era do Giro.
    assert c(_deal(magic=0), {"magic": 20760554, "comment": ""}) == "GIRO"
    # Abertura MACD em ativo da ordem mae.
    assert c(_deal(symbol="BTCUSD", magic=0), {"magic": 20260554}) == "MACD"
    # Abertura com magic em ativo sem MACD => telemetria.
    assert c(_deal(symbol="WING27", magic=10), {}) == "TELEMETRIA"
    assert c(_deal(symbol="WING27", magic=0), {}) == "MANUAL"


def test_resumir_deals_ignora_antes_da_meia_noite() -> None:
    deals = [
        _deal(entry=0, type=0, time=500.0, price=100.0),   # abertura antes da janela
        _deal(entry=1, time=900.0, profit=5.0),            # fechamento antes da janela
        _deal(entry=1, time=1100.0, profit=10.0, ticket=2),
    ]
    r = ExecutorSimulado._resumir_deals_do_dia(deals, ini_srv_ts=1000.0, offset_srv=0)
    assert r["realizado"] == 10.0
    assert r["fechados"] == 1
    assert r["wins"] == 1 and r["losses"] == 0
    assert len(r["negocios"]) == 1


def test_resumir_deals_separa_origens_e_ativos() -> None:
    deals = [
        _deal(entry=0, type=0, time=900.0, position_id=7, magic=20500001),
        _deal(entry=1, time=1100.0, position_id=7, magic=20500001, profit=20.0, symbol="WING27"),
        _deal(entry=1, time=1200.0, position_id=8, magic=20260554, profit=-4.0,
              symbol="BTCUSD", ticket=3, commission=-0.5),
    ]
    r = ExecutorSimulado._resumir_deals_do_dia(deals, ini_srv_ts=1000.0, offset_srv=0)
    assert r["por_origem"]["GIRO"]["realizado"] == 20.0
    # Realizado e liquido: lucro + comissao + swap.
    assert r["por_origem"]["MACD"]["realizado"] == -4.5
    assert r["por_origem"]["MACD"]["comissao"] == -0.5
    assert r["por_ativo"]["WING27"]["giro"] == 1
    assert r["por_ativo"]["BTCUSD"]["losses"] == 1
    assert r["wins"] == 1 and r["losses"] == 1
    assert [n["ticket"] for n in r["negocios"]] == [1, 3]


def test_resumir_deals_limita_negocios_a_200() -> None:
    deals = [_deal(entry=1, time=1000.0 + i, ticket=i, profit=1.0) for i in range(250)]
    r = ExecutorSimulado._resumir_deals_do_dia(deals, ini_srv_ts=1000.0, offset_srv=0)
    assert len(r["negocios"]) == 200
    assert r["negocios"][-1]["ticket"] == 249


def test_estimar_offset_servidor_b3(monkeypatch) -> None:
    monkeypatch.setattr(executor, "_ENV_FILE", ".env.b3")
    conta = SimpleNamespace(currency="BRL", server="XP")
    assert ExecutorSimulado._estimar_offset_servidor_mt5(conta, [], None, 0.0) == -3 * 3600


def test_estimar_offset_servidor_usa_tick_fresco() -> None:
    agora = 1_000_000.0
    tick = SimpleNamespace(time=agora + 2 * 3600 + 30)  # servidor 2h a frente
    mt5 = SimpleNamespace(symbol_info_tick=lambda _s: tick)
    conta = SimpleNamespace(currency="USD", server="Tickmill-Demo")
    assert ExecutorSimulado._estimar_offset_servidor_mt5(conta, [], mt5, agora) == 2 * 3600


def test_estimar_offset_servidor_ignora_tick_velho() -> None:
    agora = 1_000_000.0
    tick = SimpleNamespace(time=agora - 5000)  # muito defasado
    mt5 = SimpleNamespace(symbol_info_tick=lambda _s: tick)
    conta = SimpleNamespace(currency="USD", server="Tickmill-Demo")
    assert ExecutorSimulado._estimar_offset_servidor_mt5(conta, [], mt5, agora) == 2 * 3600
