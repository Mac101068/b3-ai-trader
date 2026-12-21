"""Testes dos modelos Pydantic da API (normalizacao de simbolos e validacao)."""

import pytest
from models import (
    ConfiguracaoRenkoAtivo,
    ConfiguracaoRisco,
    ControleAtivo,
    normalizar_simbolo,
)
from pydantic import ValidationError


@pytest.mark.parametrize(
    "entrada, esperado",
    [
        ("btc", "BTCUSD"),
        ("BTCUSDT", "BTCUSD"),
        ("US100", "USTEC"),
        ("ustec 100", "USTEC"),
        ("USDBRL=X", "USDBRL"),
        ("  usdjpy ", "USDJPY"),
    ],
)
def test_normalizar_simbolo_aliases(entrada: str, esperado: str) -> None:
    assert normalizar_simbolo(entrada) == esperado


def test_normalizar_simbolo_recusa_vazio() -> None:
    with pytest.raises(ValueError):
        normalizar_simbolo("   ")


def test_configuracao_risco_normaliza_ativo_e_lista() -> None:
    cfg = ConfiguracaoRisco(
        capital_total=1000,
        risco_por_operacao_pct=1,
        stop_loss_pct=1,
        take_profit_pct=2,
        ativo="btc",
        ativos=["btc", "BTCUSD", "us100"],
    )
    assert cfg.ativo == "BTCUSD"
    assert cfg.ativos == ["BTCUSD", "USTEC"]


def test_configuracao_risco_rejeita_capital_zero() -> None:
    with pytest.raises(ValidationError):
        ConfiguracaoRisco(
            capital_total=0,
            risco_por_operacao_pct=1,
            stop_loss_pct=1,
            take_profit_pct=2,
        )


def test_controle_ativo_acao_restrita() -> None:
    ok = ControleAtivo(ativo="btc", acao="pause")
    assert ok.ativo == "BTCUSD"
    with pytest.raises(ValidationError):
        ControleAtivo(ativo="BTCUSD", acao="explodir")  # type: ignore[arg-type]


def test_renko_exige_brick_positivo() -> None:
    with pytest.raises(ValidationError):
        ConfiguracaoRenkoAtivo(ativo="BTCUSD", brick_size=0)
    assert ConfiguracaoRenkoAtivo(ativo="WING27", brick_size=50).brick_size == 50
