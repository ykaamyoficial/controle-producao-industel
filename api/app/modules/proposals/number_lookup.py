"""Casamento de numero de proposta pela chave canonica (D3) e guarda de duplicata (D5).

Ponto unico para entrada do Almoxarifado, Almox+, lookup da Inspecao, numero de parcial e
criacao/renomeio de proposta. A chave vem de `number_key.canonical_proposal_key`; numero sem
digito (chave vazia) cai no texto sem espacos e em minusculas (`number_key.match_key`).
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from sqlalchemy import ColumnElement, false, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from api.app.core import error_codes
from api.app.core.exceptions import ApiError
from api.app.modules.proposals.models import Proposal
from api.app.modules.proposals.number_key import canonical_proposal_key, match_key


def row_match_key(proposal: Proposal) -> str:
    """Mesma chave de `match_key`, calculada a partir da linha (coluna gravada ou texto)."""
    return proposal.proposal_number_key or re.sub(r"\s+", "", proposal.proposal_number or "").lower()


# Entrada que PARECE um numero de proposta inteiro: prefixo opcional, digitos, parcial `-n` opcional.
# So essas entram na busca pela chave; "acme 5252" ou "lote 3" continuam so substring do texto.
_NUMBER_SHAPE = re.compile(r"^[A-Za-z]*[\s._/\\-]*[0-9]+(?:-[0-9]+)?$")


def _typed_number_key(text: str | None) -> str:
    stripped = (text or "").strip()
    return canonical_proposal_key(stripped) if _NUMBER_SHAPE.match(stripped) else ""


def number_search_clause(text: str | None) -> ColumnElement[bool]:
    """Busca livre (D3): numero digitado casa a proposta de chave igual OU a parcial dela (`CP5252` acha `CP5252-1`).

    Complementa o substring do texto original (que continua valendo para entradas parciais como `525`):
    `5252`/`cp 5252`/`CP5252` acham `CP 05252`, mas `CP5252` NAO acha `CP52520` (so o substring puro de
    digitos, `5252`, ainda acha, como sempre achou). Texto que nao parece numero devolve `false()`.
    A igualdade usa `ix_proposals_proposal_number_key`; o `LIKE 'CP5252-%'` da parcial nao (tabela pequena).
    """
    key = _typed_number_key(text)
    if not key:
        return false()
    return or_(Proposal.proposal_number_key == key, Proposal.proposal_number_key.startswith(f"{key}-", autoescape=True))


def number_search_matches(text: str | None, proposal_number: str | None) -> bool:
    """Gemeo em Python de `number_search_clause`, para filtros que rodam em memoria."""
    key = _typed_number_key(text)
    other = canonical_proposal_key(proposal_number)
    return bool(key) and bool(other) and (other == key or other.startswith(f"{key}-"))


def number_match_clause(entries: Iterable[str]) -> ColumnElement[bool]:
    """Condicao SQL: proposta cuja chave e a de algum dos numeros digitados (usa `ix_proposals_proposal_number_key`)."""
    canonical: set[str] = set()
    textual: set[str] = set()
    for entry in entries:
        key = canonical_proposal_key(entry)
        if key:
            canonical.add(key)
        elif match_key(entry):
            textual.add(match_key(entry))
    # shortcut: numero sem digito compara por regexp_replace (varredura); so ocorre com entrada sem digito, rara.
    clauses = []
    if canonical:
        clauses.append(Proposal.proposal_number_key.in_(canonical))
    if textual:
        clauses.append(func.lower(func.regexp_replace(Proposal.proposal_number, r"\s+", "", "g")).in_(textual))
    return or_(*clauses) if clauses else false()


async def proposals_with_number(session: AsyncSession, number: str, *, exclude_id: int | None = None) -> list[tuple[int, str]]:
    """(id, numero) de TODA proposta (qualquer status) que ja usa esse numero ou outro de mesma chave."""
    stmt = select(Proposal.id, Proposal.proposal_number).where(number_match_clause([number])).order_by(Proposal.id)
    if exclude_id is not None:
        stmt = stmt.where(Proposal.id != exclude_id)
    return [(int(row_id), text) for row_id, text in (await session.execute(stmt)).all()]


async def number_in_use(session: AsyncSession, number: str) -> bool:
    return bool(await proposals_with_number(session, number))


async def ensure_number_not_duplicate(session: AsyncSession, number: str, *, exclude_id: int | None = None) -> None:
    """D5: recusa (409 `PROPOSAL_NUMBER_DUPLICATE`) numero novo cuja chave ja e de OUTRA proposta com texto diferente.

    Vale para qualquer proposta existente, cancelada ou nao: a cancelada continua guardando o
    historico daquele numero. Texto identico nao e tratado aqui: segue o fluxo atual
    (`PROPOSAL_NUMBER_ALREADY_EXISTS` pela unique). `exclude_id` e a propria proposta no renomeio.
    shortcut: sem trava entre a checagem e o INSERT; duas criacoes simultaneas de variantes ainda passam
    (o indice da chave e nao unico, D4); o relatorio de duplicatas as pega.
    """
    others = await proposals_with_number(session, number, exclude_id=exclude_id)
    if not others or any(text == number for _id, text in others):
        return
    existing = others[0][1]
    raise ApiError(
        error_codes.PROPOSAL_NUMBER_DUPLICATE,
        f"O numero {number} e o mesmo da proposta {existing} ja cadastrada (muda so espaco, zero a esquerda ou hifen). Use o numero existente.",
        status_code=409,
    )
