"""Chave canonica do numero da proposta (D1): espelho do Desktop de `api/app/modules/proposals/number_key.py`.

O Desktop nao importa codigo da API, entao a regra e copiada aqui. Se mudar la, mude aqui:
tests/test_proposal_number_key_parity.py le a tabela de casos do teste da API e compara.
"""

from __future__ import annotations

import re
import unicodedata

DEFAULT_PREFIX = "CP"
KEY_MAX_LENGTH = 80

_IGNORED = re.compile(r"[\s._/\\]+")
_HAS_DIGIT = re.compile(r"[0-9]")
_DIGITS_THEN_REST = re.compile(r"^([0-9]+)(.*)$", re.DOTALL)


def canonical_proposal_key(text: str | None) -> str:
    """`CP 05252`, `cp5252`, `CP-5252`, `5252` -> `CP5252`; parcial `CP 05530-1` -> `CP5530-1`; sem digito -> ""."""
    if not text:
        return ""
    cleaned = _IGNORED.sub("", unicodedata.normalize("NFKC", text).upper())
    first_digit = _HAS_DIGIT.search(cleaned)
    if first_digit is None:
        return ""
    prefix = re.sub(r"[^A-Z]", "", cleaned[: first_digit.start()]) or DEFAULT_PREFIX
    digits, suffix = _DIGITS_THEN_REST.match(cleaned[first_digit.start():]).groups()  # type: ignore[union-attr]
    return f"{prefix}{digits.lstrip('0') or '0'}{suffix}"[:KEY_MAX_LENGTH]


def match_key(text: str | None) -> str:
    """A canonica; sem digito ela e vazia e cai no texto sem espacos em minusculas (igual a API)."""
    return canonical_proposal_key(text) or re.sub(r"\s+", "", text or "").lower()
