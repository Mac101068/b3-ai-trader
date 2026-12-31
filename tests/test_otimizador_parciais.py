import asyncio
import json
import os
import tempfile
import unittest
from unittest.mock import MagicMock

from backend_api.otimizador_parciais import (
    aplicar_parciais_no_redis,
    carregar_caminhos_por_ativo,
    otimizar_ativo_parciais,
    otimizar_parciais_laboratorio,
    simular_parciais_caminho,
)


class TestOtimizadorParciais(unittest.TestCase):
    def test_simular_parciais_caminho_2_1_1_ate_alvo(self):
        # Entrada 100, COMPRA: sobe ate +30 (bate P1=10, P2=20, Alvo=30)
        precos = [102.0, 105.0, 110.0, 115.0, 120.0, 125.0, 130.0]
        res = simular_parciais_caminho(
            entrada=100.0,
            sinal=1.0,
            precos=precos,
            p1=10.0,
            p2=20.0,
            trailing_dist=8.0,
            alvo=30.0,
            stop=15.0,
            be_offset=1.5,
            custo_pts=0.0,
        )
        self.assertTrue(res["p1_hit"])
        self.assertTrue(res["p2_hit"])
        self.assertTrue(res["alvo_hit"])
        # 0.50*10 + 0.25*20 + 0.25*30 = 5 + 5 + 7.5 = 17.5
        self.assertAlmostEqual(res["pnl_pts"], 17.5)

    def test_simular_parciais_caminho_stop_antes_p1(self):
        precos = [98.0, 95.0, 89.0, 84.0]
        res = simular_parciais_caminho(
            entrada=100.0,
            sinal=1.0,
            precos=precos,
            p1=10.0,
            p2=20.0,
            trailing_dist=8.0,
            alvo=30.0,
            stop=15.0,
            be_offset=1.5,
            custo_pts=0.0,
        )
        self.assertFalse(res["p1_hit"])
        self.assertFalse(res["p2_hit"])
        self.assertAlmostEqual(res["pnl_pts"], -15.0)

    def test_otimizar_parciais_individual_por_ativo(self):
        with tempfile.TemporaryDirectory() as tmp:
            # 6 caminhos de WING27 (MFE ~100 pts) e 6 de WDOF27 (MFE ~6 pts)
            for i in range(6):
                pts_win = [[i * 10 + j, 170000.0 + j * 15.0] for j in range(12)]
                with open(os.path.join(tmp, f"WING27_{i}.json"), "w", encoding="utf-8") as f:
                    json.dump(
                        {
                            "ativo": "WING27",
                            "lado": "COMPRA",
                            "preco_entrada": 170000.0,
                            "pontos": pts_win,
                        },
                        f,
                    )

                pts_wdo = [[i * 10 + j, 5500.0 + j * 0.5] for j in range(14)]
                with open(os.path.join(tmp, f"WDOF27_{i}.json"), "w", encoding="utf-8") as f:
                    json.dump(
                        {
                            "ativo": "WDOF27",
                            "lado": "COMPRA",
                            "preco_entrada": 5500.0,
                            "pontos": pts_wdo,
                        },
                        f,
                    )

            caminhos = carregar_caminhos_por_ativo(pastas=[tmp])
            self.assertEqual(len(caminhos["WING27"]), 6)
            self.assertEqual(len(caminhos["WDOF27"]), 6)

            res = otimizar_parciais_laboratorio(pastas=[tmp], min_trades=5)
            self.assertEqual(res["total_ativos_calibrados"], 2)
            win = res["ativos"]["WING27"]
            wdo = res["ativos"]["WDOF27"]
            self.assertGreater(win["p1_pts"], wdo["p1_pts"])
            self.assertGreater(win["alvo_pts"], win["p2_pts"])
            self.assertGreater(wdo["alvo_pts"], wdo["p2_pts"])
            self.assertEqual(win["moeda"], "BRL")
            self.assertGreater(win["seguranca_sugerida"]["break_even_usd"], 0.0)
            self.assertIn("maos", win)
            self.assertLessEqual(win["maos"]["minima"]["lote"], win["maos"]["media"]["lote"])
            self.assertLessEqual(win["maos"]["media"]["lote"], win["maos"]["maxima"]["lote"])
            self.assertGreater(win["maos"]["media"]["total_211"], 0.0)

    def test_aplicar_parciais_no_redis(self):
        async def _run():
            pipe = MagicMock()
            hsets = []
            pipe.hset = lambda k, f, v: hsets.append((k, f, json.loads(v)))

            async def _exec():
                return [1] * len(hsets)

            pipe.execute = _exec
            redis = MagicMock()
            redis.pipeline = lambda: pipe

            resultado = {
                "gerado_em": "2026-12-31T06:40:00+00:00",
                "ativos": {
                    "USTEC": {
                        "amostras": 100,
                        "p1_pts": 12.0,
                        "p2_pts": 24.0,
                        "trailing_dist_pts": 8.0,
                        "alvo_pts": 36.0,
                        "seguranca_sugerida": {
                            "break_even_usd": 12.0,
                            "trailing_gatilho_usd": 24.0,
                            "trailing_distancia_usd": 8.0,
                            "alvo_usd": 36.0,
                        },
                    }
                },
            }
            res = await aplicar_parciais_no_redis(redis, resultado)
            self.assertTrue(res["ok"])
            self.assertEqual(res["aplicados"], ["USTEC"])
            self.assertEqual(len(hsets), 2)
            self.assertEqual(hsets[0][0], "b3:config:seguranca")
            self.assertEqual(hsets[0][2]["break_even_usd"], 12.0)
            self.assertEqual(hsets[1][0], "b3:config:alvos_lab")
            self.assertEqual(hsets[1][2]["alvo_pts"], 36.0)

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
