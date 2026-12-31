import unittest
from datetime import date

from core_engine.rolagem_b3 import (
    contrato_vigente_wdo,
    contrato_vigente_win,
    resolver_ativos_b3,
    resolver_simbolo_b3,
    vencimento_wdo,
    vencimento_win,
)


class TestRolagemB3(unittest.TestCase):
    def test_vencimento_win_e_rolagem_d1(self):
        # Fevereiro/2027: dia 15 e segunda -> quarta mais proxima e 17/02/2027
        self.assertEqual(vencimento_win(2027, 2), date(2027, 2, 17))
        # Antes de D-1 (16/02/2027) -> WING27
        self.assertEqual(contrato_vigente_win(date(2026, 12, 30), dias_antes=1), "WING27")
        self.assertEqual(contrato_vigente_win(date(2027, 2, 15), dias_antes=1), "WING27")
        # No dia D-1 (16/02/2027) -> ja rola para WINJ27
        self.assertEqual(contrato_vigente_win(date(2027, 2, 16), dias_antes=1), "WINJ27")

    def test_vencimento_wdo_e_rolagem_d1(self):
        # Janeiro/2027: 01/01 feriado, 02/01 sab, 03/01 dom -> 1o dia util = 04/01/2027
        self.assertEqual(vencimento_wdo(2027, 1), date(2027, 1, 4))
        # Em 30/12/2026 ainda e WDOF27; em 31/12/2026 (D-1 util antes de 04/01) rola para WDOG27
        self.assertEqual(contrato_vigente_wdo(date(2026, 12, 30), dias_antes=1), "WDOF27")
        self.assertEqual(contrato_vigente_wdo(date(2026, 12, 31), dias_antes=1), "WDOG27")

    def test_resolver_simbolo_e_lista_b3(self):
        self.assertEqual(resolver_simbolo_b3("WINJ27", data_ref=date(2026, 12, 30)), "WING27")
        self.assertEqual(resolver_simbolo_b3("XAUUSD", data_ref=date(2026, 12, 30)), "XAUUSD")
        novos, trocas = resolver_ativos_b3(["WINJ27", "WDOF27"], data_ref=date(2026, 12, 30))
        self.assertEqual(novos, ["WING27", "WDOF27"])
        self.assertEqual(trocas, {"WINJ27": "WING27"})


if __name__ == "__main__":
    unittest.main()
