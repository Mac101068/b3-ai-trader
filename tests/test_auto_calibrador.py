"""Testes unitarios para AutoCalibrador e Laboratorio."""

import csv
import os
import tempfile
import unittest

from core_engine.auto_calibrador import (
    AutoCalibrador,
    calcular_metricas_frequencia,
    calcular_parametros_regime,
    classificar_regime,
)
from backend_api.laboratorio import carregar_resumo_csv_laboratorio


class TestAutoCalibrador(unittest.TestCase):
    def _velas(self, n=30, base=100.0, amp=1.0, step=0.2, ts_fim=1700000000.0):
        out = []
        ts0 = ts_fim - (n - 1) * 60.0
        for i in range(n):
            c = base + (i % 5) * step
            out.append({"t": ts0 + i * 60.0, "o": c, "h": c + amp, "l": c - amp, "c": c})
        return out

    def test_mercado_fechado_nao_gera_extremo(self):
        agora = 1700001000.0
        # Ultima vela ha 10 min (> 300s) + spread alto + sem bricks recentes
        velas = self._velas(n=20, base=2600.0, amp=0.5, step=0.0, ts_fim=agora - 600.0)
        tele = {"last": 2600.0, "spread_bps": 2.3, "atr_ratio": 0.58}
        m = calcular_metricas_frequencia("XAUUSD", velas, tele, brick_ref=3.5, agora_ts=agora)
        self.assertTrue(m["mercado_fechado"])
        reg, motivo = classificar_regime(m)
        self.assertEqual(reg, "FECHADO")
        self.assertIn("fechado", motivo)

    def test_spread_anomalo_com_mercado_ativo_gera_extremo(self):
        agora = 1700000000.0
        velas = self._velas(n=20, base=2600.0, amp=2.0, step=1.5, ts_fim=agora)
        tele = {"last": 2600.0, "spread_bps": 2.5, "atr_ratio": 1.15}
        m = calcular_metricas_frequencia("XAUUSD", velas, tele, brick_ref=3.5, agora_ts=agora)
        self.assertFalse(m["mercado_fechado"])
        reg, _ = classificar_regime(m)
        self.assertEqual(reg, "EXTREMO")

    def test_piso_economico_e_tick_b3(self):
        m = {"last": 130000.0, "atr_ratio": 0.5, "freq_score": 0.5}
        p_win = calcular_parametros_regime(
            "WINJ27", "BAIXA", brick_base=75.0, espaco_base=2.0,
            seg_base={"break_even_usd": 20.0, "trailing_gatilho_usd": 35.0, "trailing_distancia_usd": 15.0},
            metricas=m,
        )
        self.assertEqual(p_win["brick"] % 5.0, 0.0)
        self.assertGreaterEqual(p_win["brick"], p_win["brick_piso_econ"])

        p_wdo = calcular_parametros_regime(
            "WDOF27", "ALTA", brick_base=3.0, espaco_base=2.0,
            seg_base={"break_even_usd": 30.0, "trailing_gatilho_usd": 50.0, "trailing_distancia_usd": 20.0},
            metricas={"last": 6000.0},
        )
        self.assertEqual(p_wdo["brick"] % 0.5, 0.0)
        self.assertEqual(p_wdo["espaco_bricks"], 2.5)

    def test_histerese_e_reversibilidade_modo(self):
        ac = AutoCalibrador(modo_padrao="SUGERIR", confirmacao_s=180.0, cooldown_s=600.0)
        agora = 1700000000.0
        velas = self._velas(n=20, base=20000.0, amp=10.0, step=4.0, ts_fim=agora)
        tele_alta = {"last": 20000.0, "spread_bps": 0.3, "atr_ratio": 1.6}
        seg = {"break_even_usd": 2.0, "trailing_gatilho_usd": 4.0, "trailing_distancia_usd": 2.0}

        r1 = ac.avaliar_ativo("USTEC", velas, tele_alta, 5.0, 2.0, seg, agora_ts=agora)
        self.assertEqual(r1["regime"], "NORMAL")
        self.assertFalse(r1["aplicar"])

        # Apos 200s (> 180s) confirma ALTA, mas em SUGERIR nao aplica
        r2 = ac.avaliar_ativo("USTEC", velas, tele_alta, 5.0, 2.0, seg, agora_ts=agora + 200.0)
        self.assertEqual(r2["regime"], "ALTA")
        self.assertTrue(r2["trocou_regime"])
        self.assertFalse(r2["aplicar"])

        # Liga AUTO e desliga -> restaurar_base
        ac.atualizar_config({"modo_global": "AUTO"})
        r3 = ac.avaliar_ativo("USTEC", velas, tele_alta, 5.0, 2.0, seg, agora_ts=agora + 230.0)
        self.assertTrue(r3["aplicar"])
        ac.atualizar_config({"modo_global": "OFF"})
        r4 = ac.avaliar_ativo("USTEC", velas, tele_alta, 5.0, 2.0, seg, agora_ts=agora + 260.0)
        self.assertFalse(r4["aplicar"])
        self.assertTrue(r4["restaurar_base"])

    def test_resumo_csv_laboratorio(self):
        with tempfile.NamedTemporaryFile("w", suffix=".csv", delete=False, encoding="utf-8", newline="") as f:
            w = csv.DictWriter(f, fieldnames=[
                "ativo", "p1_hit", "p2_hit", "be_hit", "trailing_hit",
                "mfe_pts", "mae_pts", "pnl_real_pts", "pnl_regras_pts",
            ])
            w.writeheader()
            w.writerow({"ativo": "USTEC", "p1_hit": 1, "p2_hit": 1, "be_hit": 1, "trailing_hit": 0, "mfe_pts": 15.0, "mae_pts": 5.0, "pnl_real_pts": 8.0, "pnl_regras_pts": 5.5})
            w.writerow({"ativo": "USTEC", "p1_hit": 0, "p2_hit": 0, "be_hit": 0, "trailing_hit": 0, "mfe_pts": 3.0, "mae_pts": 20.0, "pnl_real_pts": -10.0, "pnl_regras_pts": -20.0})
            tmp_path = f.name
        try:
            res = carregar_resumo_csv_laboratorio(tmp_path)
            self.assertIn("USTEC", res)
            self.assertEqual(res["USTEC"]["n"], 2)
            self.assertEqual(res["USTEC"]["p1_pct"], 50.0)
            self.assertEqual(res["USTEC"]["win_rate_real_pct"], 50.0)
        finally:
            os.remove(tmp_path)


if __name__ == "__main__":
    unittest.main()
