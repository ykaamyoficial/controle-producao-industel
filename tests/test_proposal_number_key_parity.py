from __future__ import annotations

import ast
import unittest
from pathlib import Path

from app.services.proposal_number_key import canonical_proposal_key, match_key

API_TEST = Path(__file__).resolve().parents[1] / "api" / "tests" / "test_proposal_number_key.py"

# Copia literal (o Desktop nao importa a API): vale mesmo sem o arquivo da API.
LITERAL_CASES = [
    ("CP 5252", "CP5252"),
    ("cp5252", "CP5252"),
    ("CP05252", "CP5252"),
    ("CP-5252", "CP5252"),
    (" cp 05252 ", "CP5252"),
    ("CP 05.252", "CP5252"),
    ("CP_05252", "CP5252"),
    ("CP/05252", "CP5252"),
    ("CP\\05252", "CP5252"),
    ("5252", "CP5252"),
    ("  -5252", "CP5252"),
    ("CP 05530-1", "CP5530-1"),
    ("CP05277-P1", "CP5277-P1"),
    ("CP 05493 - 1", "CP5493-1"),
    ("", ""),
    (None, ""),
    ("CP", ""),
    ("sem numero", ""),
    ("AB 0123", "AB123"),
    ("CP 000", "CP0"),
    ("CP 05252", "CP5252"),
    ("ＣＰ５２５２", "CP5252"),
]


def _api_cases() -> list[tuple[str | None, str]]:
    tree = ast.parse(API_TEST.read_text(encoding="utf-8"))
    for node in tree.body:
        if isinstance(node, ast.Assign) and any(isinstance(t, ast.Name) and t.id == "CASES" for t in node.targets):
            return ast.literal_eval(node.value)
    raise AssertionError("CASES nao encontrada em api/tests/test_proposal_number_key.py")


class ProposalNumberKeyParityTests(unittest.TestCase):
    def test_literal_table(self):
        for raw, expected in LITERAL_CASES:
            with self.subTest(raw=raw):
                self.assertEqual(canonical_proposal_key(raw), expected)

    def test_same_cases_as_the_api_test(self):
        if not API_TEST.exists():
            self.skipTest("api/tests nao esta neste pacote")
        cases = _api_cases()
        self.assertGreater(len(cases), 20)
        for raw, expected in cases:
            with self.subTest(raw=raw):
                self.assertEqual(canonical_proposal_key(raw), expected)

    def test_match_key_falls_back_to_text_without_digits(self):
        self.assertEqual(match_key("cp 05252"), "CP5252")
        self.assertEqual(match_key("Sem  Numero"), "semnumero")
        self.assertEqual(match_key(None), "")


if __name__ == "__main__":
    unittest.main()
