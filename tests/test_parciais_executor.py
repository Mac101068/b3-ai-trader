import asyncio
import os
import time
import unittest
from datetime import datetime, timezone, timedelta
from unittest.mock import AsyncMock, patch

os.environ.setdefault("PONTE_DIR_MT5", ".")

import core_engine.executor as executor_mod
from core_engine.executor import ExecutorSimulado


TZ_BRT = timezone(timedelta(hours=-3))


class TestParciaisExecutor(unittest.TestCase):
    def test_calcular_parcial_volume_2_1_1_b3(self):
        # 4 contratos -> P1 fecha 2 (sobra 2), P2 fecha 1 (sobra 1 para trailing)
        v1 = ExecutorSimulado._calcular_parcial_volume(4.0, 4.0, 0.50, step=1.0, min_lote=1.0)
        self.assertEqual(v1, 2.0)
        v2 = ExecutorSimulado._calcular_parcial_volume(4.0, 2.0, 0.25, step=1.0, min_lote=1.0)
        self.assertEqual(v2, 1.0)

    def test_calcular_parcial_volume_forex(self):
        # 0.08 lote -> P1=0.04 (sobra 0.04), P2=0.02 (sobra 0.02)
        v1 = ExecutorSimulado._calcular_parcial_volume(0.08, 0.08, 0.50, step=0.01, min_lote=0.01)
        self.assertAlmostEqual(v1, 0.04)
        v2 = ExecutorSimulado._calcular_parcial_volume(0.08, 0.04, 0.25, step=0.01, min_lote=0.01)
        self.assertAlmostEqual(v2, 0.02)

    def test_calcular_parcial_volume_minimo_indivisivel(self):
        # Lote 0.01 ou 1 contrato nao divide
        self.assertEqual(ExecutorSimulado._calcular_parcial_volume(0.01, 0.01, 0.50, step=0.01, min_lote=0.01), 0.0)
        self.assertEqual(ExecutorSimulado._calcular_parcial_volume(1.0, 1.0, 0.50, step=1.0, min_lote=1.0), 0.0)

    def test_fora_janela_macd_entrada(self):
        ant = os.environ.get("EXECUTOR_MACD_JANELA_BRT")
        try:
            os.environ["EXECUTOR_MACD_JANELA_BRT"] = "08:00-20:00"
            dt_madrugada = datetime(2026, 12, 30, 2, 30, tzinfo=TZ_BRT)
            dt_pregao = datetime(2026, 12, 30, 10, 15, tzinfo=TZ_BRT)
            dt_noite = datetime(2026, 12, 30, 21, 0, tzinfo=TZ_BRT)
            self.assertTrue(ExecutorSimulado._fora_janela_macd_entrada(dt_madrugada))
            self.assertFalse(ExecutorSimulado._fora_janela_macd_entrada(dt_pregao))
            self.assertTrue(ExecutorSimulado._fora_janela_macd_entrada(dt_noite))

            os.environ["EXECUTOR_MACD_JANELA_BRT"] = "0"
            self.assertFalse(ExecutorSimulado._fora_janela_macd_entrada(dt_madrugada))
        finally:
            if ant is None:
                os.environ.pop("EXECUTOR_MACD_JANELA_BRT", None)
            else:
                os.environ["EXECUTOR_MACD_JANELA_BRT"] = ant

    def test_parciais_manuais_concorrentes_nao_duplicam_p1_ou_p2(self):
        async def _run():
            ex = ExecutorSimulado.__new__(ExecutorSimulado)
            ex._parciais_manuais = {
                410641384: {
                    "ticket": 410641384,
                    "ativo": "BTCUSD",
                    "lado": "VENDA",
                    "preco_entrada": 50672.5,
                    "lote_inicial": 1.0,
                    "lote_atual": 1.0,
                    "parcial_p1_feita": False,
                    "parcial_p2_feita": False,
                }
            }
            ex._parciais_manuais_locks = {}
            ex._ler_seguranca_usd = AsyncMock(
                return_value={"BTCUSD": {"break_even_usd": 5.0, "trailing_gatilho_usd": 15.0}}
            )
            ex._seguranca_usd_do_ativo = lambda seg_map, ativo: seg_map.get(ativo, {})
            ex._passo_e_min_lote = lambda ativo: (0.01, 0.01)
            ex._preco_para_lucro_usd = lambda pos, usd, lote=None: 50660.0
            pnl_atual = {"val": 8.0}
            ex._pnl_usd = lambda pos, preco, lote=None: pnl_atual["val"]
            ex._salvar_parciais_manuais = AsyncMock()
            ex._mover_stop_ticket_mt5_sync = lambda ticket, sl: None

            chamadas = []

            def _fake_fechar(ativo, lado, vol, ticket, motivo):
                time.sleep(0.03)
                chamadas.append((ticket, motivo, vol))
                return {"ok": True, "volume_fechado": vol}

            ex._fechar_parcial_mt5_sync = _fake_fechar

            payload_tick = {"bid": 50640.0, "ask": 50641.0, "preco": 50640.0}
            dados_mt5 = {
                "posicoes": [
                    {
                        "ticket": 410641384,
                        "origem": "MANUAL",
                        "ativo": "BTCUSD",
                        "lote": 1.0,
                        "lucro_usd": 8.0,
                        "preco_atual": 50641.0,
                    }
                ]
            }

            with patch.object(executor_mod, "PARCIAIS_MANUAIS_ATIVO", True), patch.object(
                executor_mod, "ENVIAR_MT5", True
            ):
                # Dispara P1 concorrente (tick + telemetria MT5): apenas 1 P1 deve executar
                await asyncio.gather(
                    ex._processar_parciais_manuais("BTCUSD", payload_tick),
                    ex._processar_parciais_manuais_mt5(dados_mt5),
                )
                self.assertEqual(chamadas, [(410641384, "parcial_p1", 0.5)])
                self.assertAlmostEqual(ex._parciais_manuais[410641384]["lote_atual"], 0.5)
                self.assertTrue(ex._parciais_manuais[410641384]["parcial_p1_feita"])

                # Dispara P2 concorrente (tick + telemetria MT5): apenas 1 P2 deve executar
                pnl_atual["val"] = 20.0
                dados_mt5["posicoes"][0]["lote"] = 0.5
                dados_mt5["posicoes"][0]["lucro_usd"] = 10.0
                await asyncio.gather(
                    ex._processar_parciais_manuais("BTCUSD", payload_tick),
                    ex._processar_parciais_manuais_mt5(dados_mt5),
                )
                self.assertEqual(
                    chamadas,
                    [(410641384, "parcial_p1", 0.5), (410641384, "parcial_p2", 0.25)],
                )
                self.assertAlmostEqual(ex._parciais_manuais[410641384]["lote_atual"], 0.25)
                self.assertTrue(ex._parciais_manuais[410641384]["parcial_p2_feita"])

        asyncio.run(_run())

    def test_parciais_manuais_desativadas_nao_encerram_ordens_manuais(self):
        async def _run():
            ex = ExecutorSimulado.__new__(ExecutorSimulado)
            ex._parciais_manuais = {
                410641384: {
                    "ticket": 410641384,
                    "ativo": "BTCUSD",
                    "lado": "VENDA",
                    "preco_entrada": 50672.5,
                    "lote_inicial": 1.0,
                    "lote_atual": 1.0,
                    "parcial_p1_feita": False,
                    "parcial_p2_feita": False,
                }
            }
            ex._parciais_manuais_locks = {}
            chamadas = []
            ex._fechar_parcial_mt5_sync = lambda *a, **kw: chamadas.append(a)

            payload_tick = {"bid": 50640.0, "ask": 50641.0, "preco": 50640.0}
            dados_mt5 = {
                "posicoes": [
                    {
                        "ticket": 410641384,
                        "origem": "MANUAL",
                        "ativo": "BTCUSD",
                        "lote": 1.0,
                        "lucro_usd": 20.0,
                        "preco_atual": 50641.0,
                    }
                ]
            }

            with patch.object(executor_mod, "PARCIAIS_MANUAIS_ATIVO", False):
                await ex._processar_parciais_manuais("BTCUSD", payload_tick)
                await ex._processar_parciais_manuais_mt5(dados_mt5)
                self.assertEqual(chamadas, [])
                self.assertAlmostEqual(ex._parciais_manuais[410641384]["lote_atual"], 1.0)
                self.assertFalse(ex._parciais_manuais[410641384]["parcial_p1_feita"])

        self.assertFalse(executor_mod.PARCIAIS_MANUAIS_ATIVO)
        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
