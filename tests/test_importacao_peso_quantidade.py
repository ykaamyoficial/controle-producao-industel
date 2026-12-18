import unittest
from decimal import Decimal
from types import SimpleNamespace

from app.services.proposal_import.compatibility import _peso_por_peca
from app.services.proposal_import.nomus_rule_parser import _parse_quantity
from app.ui.proposal_import_dialog import quantity_text


def _item(total, quantity, unit_weight=None):
    return SimpleNamespace(total_weight=total, quantity=quantity, unit_weight=unit_weight)


def _result(source):
    return SimpleNamespace(metadata=SimpleNamespace(source=source))


class ImportacaoPesoQuantidadeTests(unittest.TestCase):
    def test_nomus_divide_peso_total_pela_quantidade(self):
        self.assertEqual(_peso_por_peca(_item(Decimal("10"), Decimal("4")), _result("nomus_api")), Decimal("2.5000"))

    def test_nomus_prefere_peso_unitario_quando_existe(self):
        self.assertEqual(_peso_por_peca(_item(Decimal("10"), Decimal("4"), Decimal("3")), _result("nomus_api")), Decimal("3"))

    def test_nomus_sem_quantidade_valida_nao_inventa_peso(self):
        self.assertIsNone(_peso_por_peca(_item(Decimal("10"), Decimal("0")), _result("nomus_api")))
        self.assertIsNone(_peso_por_peca(_item(Decimal("10"), None), _result("nomus_api")))

    def test_pdf_mantem_o_peso_como_veio(self):
        self.assertEqual(_peso_por_peca(_item(Decimal("10"), Decimal("4")), _result("pdf")), Decimal("10"))

    def test_quantidade_fracionada_nao_e_cortada(self):
        self.assertEqual(_parse_quantity("2,5"), Decimal("2.5"))
        self.assertEqual(_parse_quantity("3"), 3)

    def test_quantidade_na_tabela(self):
        self.assertEqual(quantity_text(Decimal("1.125")), "1,125")
        self.assertEqual(quantity_text(2.5), "2,5")
        self.assertEqual(quantity_text(3), "3")
        self.assertEqual(quantity_text(None), "")


if __name__ == "__main__":
    unittest.main()
