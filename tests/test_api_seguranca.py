"""Testes do middleware de token e da configuracao de CORS da API."""

import main
from fastapi.testclient import TestClient

TOKEN = "token-de-teste"


def _cliente(monkeypatch, token: str = TOKEN) -> TestClient:
    monkeypatch.setattr(main, "API_TOKEN", token)
    # Sem Redis no teste: o endpoint responde 503 antes de qualquer escrita.
    return TestClient(main.app)


def test_sem_token_configurado_api_continua_aberta(monkeypatch) -> None:
    cliente = _cliente(monkeypatch, token="")
    r = cliente.post("/api/controle/panico")
    assert r.status_code != 401


def test_escrita_sem_token_e_recusada(monkeypatch) -> None:
    cliente = _cliente(monkeypatch)
    r = cliente.post("/api/controle/panico")
    assert r.status_code == 401
    assert "Token" in r.json()["detail"]


def test_escrita_com_token_errado_e_recusada(monkeypatch) -> None:
    cliente = _cliente(monkeypatch)
    r = cliente.post("/api/controle/panico", headers={"Authorization": "Bearer errado"})
    assert r.status_code == 401


def test_escrita_com_token_certo_passa_do_middleware(monkeypatch) -> None:
    cliente = _cliente(monkeypatch)
    r = cliente.post("/api/controle/panico", headers={"Authorization": f"Bearer {TOKEN}"})
    # Passou do middleware (o 401 saiu); sem Redis o endpoint responde 503.
    assert r.status_code != 401


def test_leitura_nao_exige_token(monkeypatch) -> None:
    cliente = _cliente(monkeypatch)
    r = cliente.get("/api/status")
    assert r.status_code != 401


def test_cors_nao_libera_qualquer_origem_por_padrao(monkeypatch) -> None:
    cliente = TestClient(main.app)
    r = cliente.options(
        "/api/status",
        headers={
            "Origin": "http://malicioso.example",
            "Access-Control-Request-Method": "GET",
        },
    )
    assert r.headers.get("access-control-allow-origin") in (None, "")
