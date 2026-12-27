"""Panico, "operar" desligado e ZERAR: o que o operador manda parar tem que parar."""

import asyncio
import json
import re
from pathlib import Path

import executor as ex
import main
import ponte_macos as pm
import pytest
from fastapi.testclient import TestClient

RAIZ = Path(__file__).resolve().parent.parent


class RedisFalso:
    """So o necessario para os caminhos testados."""

    def __init__(self) -> None:
        self.dados: dict = {}
        self.publicados: list = []

    async def get(self, chave):
        return self.dados.get(chave)

    async def set(self, chave, valor, **_):
        self.dados[chave] = valor

    async def delete(self, chave):
        self.dados.pop(chave, None)

    async def hgetall(self, _chave):
        return {}

    async def publish(self, _canal, texto):
        self.publicados.append(json.loads(texto))
        return 1

    def __getattr__(self, _nome):
        async def nada(*_a, **_k):
            return None

        return nada


class EscritorFalso:
    def get_extra_info(self, _nome):
        return "teste"

    def close(self):
        pass

    async def wait_closed(self):
        pass


def _tick(preco: float, **extra) -> dict:
    return {
        "ativo": "USTEC", "point": 0.01, "bid": preco, "ask": preco, "last": preco,
        "dentro_horario": True, "robo_ativo": True, "pode_operar": True, **extra,
    }


@pytest.fixture
def executor(monkeypatch):
    monkeypatch.setattr(ex, "ENVIAR_MT5", False)
    monkeypatch.setattr(ex.GiroRenko, "ativo", True)
    monkeypatch.setattr(ex.GiroRenko, "modo", "hedge_b3")
    monkeypatch.setattr(ex.GiroRenko, "filtro_macd", False)
    monkeypatch.setattr(ex.GiroRenko, "hedge_filtro_exaustao", False)
    monkeypatch.setattr(ex.GiroRenko, "ativos_permitidos", set())
    return ex.ExecutorSimulado(RedisFalso())


def _pernas(executor) -> list:
    return executor.giro.ativos["USTEC"]["hedge"]["abertas"]


async def _subir(executor, **extra) -> None:
    await executor.processar(_tick(20000.0, **extra))
    brick = executor.giro._spec_hedge_b3("USTEC", 20000.0)["brick"]
    await executor.processar(_tick(20000.0 + brick * 1.1, **extra))


# --------------------------------------------------------------------- operar
def test_giro_abre_com_operar_ligado(executor) -> None:
    asyncio.run(_subir(executor))
    assert len(_pernas(executor)) == 1


@pytest.mark.parametrize("extra", [{"robo_ativo": False}, {"bloqueado_por_comando": True}])
def test_giro_nao_abre_com_operar_desligado_ou_bloqueio(executor, extra) -> None:
    asyncio.run(_subir(executor, **extra))
    assert _pernas(executor) == []


def test_operar_desligado_ainda_realiza_o_alvo(executor) -> None:
    async def cenario():
        await _subir(executor)
        alvo = _pernas(executor)[0]["preco_alvo"]
        await executor.processar(_tick(alvo + 0.01, robo_ativo=False))

    asyncio.run(cenario())
    assert _pernas(executor) == []


# --------------------------------------------------------------------- panico
def test_panico_zera_giro_bloqueia_e_so_libera_com_desbloqueio(executor) -> None:
    async def cenario():
        await _subir(executor)
        assert len(_pernas(executor)) == 1
        res = await executor._panico()
        assert res["ok"] and executor.bloqueado
        assert _pernas(executor) == []
        await executor.processar(_tick(20100.0))
        assert _pernas(executor) == []
        # Reinicio do executor continua bloqueado.
        novo = ex.ExecutorSimulado(executor.redis)
        await novo._carregar_controles()
        assert novo.bloqueado

    asyncio.run(cenario())


def _mt5_simulado(monkeypatch, retratos: list) -> dict:
    chamadas: dict = {"zerados": [], "manuais": [], "pendentes": 0}
    fila = iter(retratos)
    monkeypatch.setattr(ex, "ENVIAR_MT5", True)
    monkeypatch.setattr(ex, "PANICO_ESPERA_S", 0.0)
    monkeypatch.setattr(ex.ExecutorSimulado, "_ler_mt5", staticmethod(lambda: next(fila)))

    async def zerar(_self, sym):
        chamadas["zerados"].append(sym)

    def manual(sym):
        chamadas["manuais"].append(sym)
        return {"ok": True}

    def pendentes():
        chamadas["pendentes"] += 1
        return {"ok": True}

    monkeypatch.setattr(ex.ExecutorSimulado, "_zerar_ativo", zerar)
    monkeypatch.setattr(ex.ExecutorSimulado, "_zerar_manual_ativo_mt5_sync", staticmethod(manual))
    monkeypatch.setattr(ex.ExecutorSimulado, "_cancelar_todas_pendentes_mt5_sync", staticmethod(pendentes))
    return chamadas


def test_panico_alcanca_posicoes_que_so_existem_no_mt5(executor, monkeypatch) -> None:
    aberta = {"posicoes": [{"simbolo": "XAUUSD", "origem": "MANUAL"}]}
    chamadas = _mt5_simulado(monkeypatch, [aberta, {"posicoes": []}])
    res = asyncio.run(executor._panico())
    assert res == {"ok": True, "bloqueado": True, "restantes": 0, "erros": []}
    assert chamadas == {"zerados": ["XAUUSD"], "manuais": ["XAUUSD"], "pendentes": 1}


def test_panico_nao_diz_ok_se_sobrou_posicao(executor, monkeypatch) -> None:
    aberta = {"posicoes": [{"simbolo": "XAUUSD"}]}
    chamadas = _mt5_simulado(monkeypatch, [aberta] * 4)
    res = asyncio.run(executor._panico())
    assert not res["ok"] and res["restantes"] == 1
    assert chamadas["zerados"] == ["XAUUSD", "XAUUSD"]


def test_panico_nao_diz_ok_sem_conseguir_ler_o_mt5(executor, monkeypatch) -> None:
    _mt5_simulado(monkeypatch, [None] * 4)
    res = asyncio.run(executor._panico())
    assert not res["ok"] and res["restantes"] is None


def test_ponte_zera_mae_e_giro_e_reconexao_nao_desbloqueia(monkeypatch, tmp_path) -> None:
    monkeypatch.setattr(pm, "DIR_MT5_ARQUIVOS", str(tmp_path))

    async def cenario():
        ponte = pm.PonteMacOS()
        ponte.redis = RedisFalso()
        ponte._ativos_arquivo = {"USTEC"}
        await ponte._tratar_comando('{"acao": "ZERAR_E_BLOQUEAR"}')
        assert (tmp_path / "ponte_cmd_USTEC.txt").read_text().split() == ["ZERAR", "GIRO_ZERAR"]
        assert ponte.bloqueado_por_comando

        leitor = asyncio.StreamReader()
        leitor.feed_eof()
        await ponte._atender_ea(leitor, EscritorFalso())
        assert ponte.bloqueado_por_comando

        # Outra instancia (ponte reiniciada) le o bloqueio persistido.
        nova = pm.PonteMacOS()
        nova.redis = ponte.redis
        await nova.ler_controle()
        assert nova.bloqueado_por_comando

        await ponte.redis.delete(pm.CHAVE_BLOQUEIO_PANICO)
        await ponte._tratar_comando('{"acao": "DESBLOQUEAR"}')
        await ponte.ler_controle()
        assert not ponte.bloqueado_por_comando

    asyncio.run(cenario())


@pytest.mark.parametrize("resposta, confirmado", [({"ok": True, "restantes": 0}, True), (None, False)])
def test_api_panico_persiste_bloqueio_e_nao_finge_confirmacao(monkeypatch, resposta, confirmado) -> None:
    redis = RedisFalso()

    async def executar(_redis, _payload, timeout_s):
        if resposta is None:
            raise main.HTTPException(status_code=504, detail="sem resposta")
        return resposta

    monkeypatch.setattr(main, "redis_client", redis)
    monkeypatch.setattr(main, "API_TOKEN", "")
    monkeypatch.setattr(main, "_executar_comando_mt5_com_resposta", executar)
    cliente = TestClient(main.app)
    r = cliente.post("/api/controle/panico").json()
    assert r["confirmado"] is confirmado
    assert redis.dados[main.CHAVE_BLOQUEIO_PANICO]
    assert cliente.post("/api/controle/desbloquear").json()["bloqueado"] is False
    assert main.CHAVE_BLOQUEIO_PANICO not in redis.dados
    assert redis.publicados[-1]["acao"] == "DESBLOQUEAR"


def test_chave_do_bloqueio_e_a_mesma_nos_tres_processos() -> None:
    assert ex.CHAVE_BLOQUEIO_PANICO == pm.CHAVE_BLOQUEIO_PANICO == main.CHAVE_BLOQUEIO_PANICO


# ---------------------------------------------------------------------- ZERAR
@pytest.mark.parametrize(
    "magic, fecha", [(0, False), (20260554, True), (20260101, True), (20760554, False)]
)
def test_zerar_do_ea_poupa_manuais_e_giro(magic, fecha) -> None:
    """Avalia a condicao escrita no EA (nao ha compilador MQL5 no CI)."""
    fonte = (RAIZ / "mql5_bridge" / "PonteMacB3.mq5").read_text(encoding="utf-8")
    corpo = fonte.split("bool EhMagicPrincipal", 1)[1]
    expr = re.search(r"return (.+?);", corpo).group(1)
    expr = expr.replace("&&", "and").replace("||", "or").replace("UL", "")
    valores = {"posMagic": magic, "g_magic": 20260554, "InpMagic": 0}
    assert eval(expr, {"__builtins__": {}}, valores) is fecha
    assert "if(!EhMagicPrincipal(posMagic))" in fonte.split("int ZerarTudo()", 1)[1].split("PositionClose", 1)[0]
