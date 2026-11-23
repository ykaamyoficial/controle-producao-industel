from __future__ import annotations

import ast
import unittest
from pathlib import Path

from app.services.proposal_number_key import canonical_proposal_key, match_key, number_search_matches, proposal_number_matches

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

    def test_number_search_matches_twin_of_the_api(self):
        # Mesmos casos de NumberSearchPureTests.test_gemeo_python (api/tests/test_proposal_number_search_integration.py).
        for typed, number, expected in (
            ("cp5252", "CP 05252", True), ("5252", "CP 05252-1", True), ("5252", "CP 52520", False), ("CP5252", "CP 52520", False),
            ("cliente", "CP 05252", False), ("CP 5252 obra", "CP 05252", False), (None, "CP 05252", False), ("5252", None, False),
        ):
            with self.subTest(typed=typed, number=number):
                self.assertEqual(number_search_matches(typed, number), expected)

    def test_proposal_number_matches_is_substring_or_key(self):
        self.assertTrue(proposal_number_matches("525", "CP 05252"))
        self.assertTrue(proposal_number_matches("CP5252", "CP 05252"))
        self.assertTrue(proposal_number_matches("cp 05252", "CP 05252-1"))
        self.assertFalse(proposal_number_matches("CP5252", "CP 52520"))
        self.assertTrue(proposal_number_matches("5252", "CP 52520"))
        self.assertFalse(proposal_number_matches("", "CP 05252"))


if __name__ == "__main__":
    unittest.main()
