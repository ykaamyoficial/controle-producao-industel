from __future__ import annotations

import importlib.util
import unittest
from pathlib import Path

from api.app.modules.proposals.number_key import canonical_proposal_key, match_key, suggest_similar_keys

MIGRATION = Path(__file__).resolve().parents[1] / "alembic" / "versions" / "20261123_0048_proposal_number_key.py"

CASES = [
    # D1: variantes do mesmo numero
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
    ("05252", "CP5252"),
    ("  -5252", "CP5252"),
    # parciais: o sufixo ficou como veio (em maiusculas); -1 e -P1 sao chaves diferentes
    ("CP 05530-1", "CP5530-1"),
    ("CP05277-P1", "CP5277-P1"),
    ("cp 05277-p1", "CP5277-P1"),
    ("CP 05493 - 1", "CP5493-1"),
    # sem chave
    ("", ""),
    (None, ""),
    ("   ", ""),
    ("CP", ""),
    ("sem numero", ""),
    # prefixo estranho e mantido; nao inventa CP
    ("AB 0123", "AB123"),
    ("ab-0123-2", "AB123-2"),
    # zero
    ("CP 0", "CP0"),
    ("CP 000", "CP0"),
    # unicode: NBSP, espaco fino, largura total
    ("CP 05252", "CP5252"),
    (" cp 5252 ", "CP5252"),
    ("ＣＰ５２５２", "CP5252"),
]


class CanonicalProposalKeyTests(unittest.TestCase):
    def test_table(self):
        for raw, expected in CASES:
            with self.subTest(raw=raw):
                self.assertEqual(canonical_proposal_key(raw), expected)

    def test_partial_variants_are_distinct_keys(self):
        self.assertNotEqual(canonical_proposal_key("CP05277-1"), canonical_proposal_key("CP05277-P1"))
        self.assertNotEqual(canonical_proposal_key("CP05277-1"), canonical_proposal_key("CP05277"))

    def test_idempotent(self):
        for raw, _ in CASES:
            key = canonical_proposal_key(raw)
            self.assertEqual(canonical_proposal_key(key), key)

    def test_never_longer_than_column(self):
        self.assertLessEqual(len(canonical_proposal_key("CP" + "9" * 200)), 80)

    def test_migration_copy_matches_app_function(self):
        # A 0048 carrega uma copia da regra para o backfill; as duas nao podem divergir.
        spec = importlib.util.spec_from_file_location("migration_0048", MIGRATION)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        for raw, _ in CASES + [("CP 05493-1", ""), ("CP05530", ""), ("CP 05531", "")]:
            with self.subTest(raw=raw):
                self.assertEqual(module._canonical_proposal_key(raw), canonical_proposal_key(raw))


class SuggestSimilarKeysTests(unittest.TestCase):
    def test_each_kind_of_error_is_found(self):
        for query, candidate in (("CP5251", "CP5252"), ("CP525", "CP5252"), ("CP52522", "CP5252"), ("CP5522", "CP5252")):
            with self.subTest(query=query):
                self.assertEqual(suggest_similar_keys(query, [candidate]), [candidate])

    def test_two_edits_are_not_suggested(self):
        self.assertEqual(suggest_similar_keys("CP5200", ["CP5252"]), [])
        self.assertEqual(suggest_similar_keys("CP5252", ["CP2525"]), [])

    def test_same_prefix_and_suffix_only_and_not_itself(self):
        self.assertEqual(suggest_similar_keys("CP5252", ["AB5252", "AB5253", "CP5252", "CP5252-1", "CP5253-1"]), [])
        self.assertEqual(suggest_similar_keys("CP5252-1", ["CP5253-1", "CP5253", "CP5252"]), ["CP5253-1"])

    def test_ordering_limit_and_dedupe(self):
        candidates = ["CP5259", "CP5253", "CP5253", "CP5251", "CP5255", "CP5256", "CP5257", "CP5258"]
        self.assertEqual(suggest_similar_keys("CP5252", candidates), ["CP5251", "CP5253", "CP5255", "CP5256", "CP5257"])
        self.assertEqual(suggest_similar_keys("CP5252", candidates, limit=2), ["CP5251", "CP5253"])
        self.assertEqual(suggest_similar_keys("CP5252", candidates, limit=0), [])

    def test_empty_short_or_invalid_query(self):
        self.assertEqual(suggest_similar_keys("", ["CP5252"]), [])
        self.assertEqual(suggest_similar_keys("CP12", ["CP13", "CP11"]), [])
        self.assertEqual(suggest_similar_keys("lixo", ["CP5252"]), [])

    def test_accepts_generator(self):
        self.assertEqual(suggest_similar_keys("CP5251", (k for k in ["CP5252"])), ["CP5252"])


class MatchKeyTests(unittest.TestCase):
    def test_usa_a_chave_canonica_e_cai_no_texto_sem_digito(self):
        self.assertEqual(match_key(" cp 05252 "), "CP5252")
        self.assertEqual(match_key("E-NULO "), "e-nulo")
        self.assertEqual(match_key("E - NULO"), "e-nulo")
        self.assertEqual((match_key(""), match_key(None), match_key("   ")), ("", "", ""))


if __name__ == "__main__":
    unittest.main()
