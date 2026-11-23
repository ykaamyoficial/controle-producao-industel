"""Chave canonica do numero da proposta (D1) e sugestoes por parecido (D3).

Funcoes puras, sem banco. A migration 20261123_0048 guarda uma COPIA de
`canonical_proposal_key` para o backfill; se esta regra mudar, e preciso uma
migration nova de recalculo (tests/test_proposal_number_key.py compara as duas).
"""

from __future__ import annotations

import re
import unicodedata
from collections.abc import Iterable

DEFAULT_PREFIX = "CP"
KEY_MAX_LENGTH = 80  # igual a proposals.proposal_number

# Espacos (inclui NBSP depois do NFKC), ponto, underline, barras: nunca contam.
_IGNORED = re.compile(r"[\s._/\\]+")
_HAS_DIGIT = re.compile(r"[0-9]")
_DIGITS_THEN_REST = re.compile(r"^([0-9]+)(.*)$", re.DOTALL)
_KEY_PARTS = re.compile(r"^([A-Z]*)([0-9]+)(.*)$", re.DOTALL)
_MIN_DIGITS_FOR_SUGGESTION = 3


def canonical_proposal_key(text: str | None) -> str:
    """`CP 05252`, `cp5252`, `CP-5252`, `5252` -> `CP5252`; parcial `CP 05530-1` -> `CP5530-1`.

    Sem digito (ou vazio) devolve "" (nao casa nada). Prefixo que nao e CP e mantido.
    """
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
    """Chave de casamento/agrupamento de um numero digitado.

    A canonica; sem digito ela e vazia (nao casa nada), entao cai no texto sem espacos e em
    minusculas (numeros sem digito so existem em teste/dado antigo e continuam achaveis).
    """
    return canonical_proposal_key(text) or re.sub(r"\s+", "", text or "").lower()


def _within_one_edit(a: str, b: str) -> bool:
    """Distancia <= 1: uma troca, um a mais/a menos, ou dois vizinhos trocados de lugar."""
    if a == b:
        return True
    if abs(len(a) - len(b)) > 1:
        return False
    if len(a) == len(b):
        diff = [i for i in range(len(a)) if a[i] != b[i]]
        if len(diff) == 1:
            return True
        return len(diff) == 2 and diff[1] == diff[0] + 1 and a[diff[0]] == b[diff[1]] and a[diff[1]] == b[diff[0]]
    short, long_ = (a, b) if len(a) < len(b) else (b, a)
    i = 0
    while i < len(short) and short[i] == long_[i]:
        i += 1
    return short[i:] == long_[i + 1:]


def suggest_similar_keys(query_key: str, candidates: Iterable[str], limit: int = 5) -> list[str]:
    """Ate `limit` chaves parecidas com `query_key` ("Voce quis dizer...?").

    Mesmo prefixo e mesmo sufixo de parcial; digitos a no maximo 1 edicao (troca, falta,
    sobra ou vizinhos invertidos). A propria chave nunca e sugerida. Ordem: mais proxima
    numericamente primeiro. Consulta com menos de 3 digitos nao sugere nada (muito ruido).
    shortcut: compara contra todas as chaves recebidas (O(n)); com milhares e ok, filtrar no SQL se passar de dezenas de milhares.
    """
    query = _KEY_PARTS.match(query_key or "")
    if query is None or limit <= 0 or len(query.group(2)) < _MIN_DIGITS_FOR_SUGGESTION:
        return []
    q_prefix, q_digits, q_suffix = query.groups()
    found: dict[str, int] = {}
    for candidate in candidates:
        if not candidate or candidate == query_key or candidate in found:
            continue
        parts = _KEY_PARTS.match(candidate)
        if parts is None or parts.group(1) != q_prefix or parts.group(3) != q_suffix:
            continue
        if _within_one_edit(q_digits, parts.group(2)):
            found[candidate] = abs(int(parts.group(2)) - int(q_digits))
    return sorted(found, key=lambda key: (found[key], key))[:limit]
