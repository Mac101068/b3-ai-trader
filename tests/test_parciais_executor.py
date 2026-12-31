import os
import unittest
from datetime import datetime, timezone, timedelta

os.environ.setdefault("PONTE_DIR_MT5", ".")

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


if __name__ == "__main__":
    unittest.main()
