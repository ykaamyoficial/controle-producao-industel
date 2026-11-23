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


# Espelho de `_NUMBER_SHAPE` da API (number_lookup.py): so entrada que PARECE um numero inteiro vira chave.
_NUMBER_SHAPE = re.compile(r"^[A-Za-z]*[\s._/\\-]*[0-9]+(?:\s*-\s*[Pp]?[0-9]+)?$")


def typed_number_key(text: str | None) -> str:
    stripped = (text or "").strip()
    return canonical_proposal_key(stripped) if _NUMBER_SHAPE.match(stripped) else ""


def looks_like_number(text: str | None) -> bool:
    return bool(typed_number_key(text))


def number_search_matches(text: str | None, proposal_number: str | None) -> bool:
    """Espelho de `number_search_matches` da API: chave igual OU parcial dela (`CP5252` acha `CP5252-1`)."""
    key = typed_number_key(text)
    other = canonical_proposal_key(proposal_number)
    return bool(key) and bool(other) and (other == key or other.startswith(f"{key}-"))


def proposal_number_matches(text: str | None, proposal_number: str | None) -> bool:
    """Busca livre pelo numero (D3), como a API: trecho do numero original (sem caixa) OU a chave."""
    needle = (text or "").strip().lower()
    return bool(needle) and (needle in (proposal_number or "").lower() or number_search_matches(needle, proposal_number))
