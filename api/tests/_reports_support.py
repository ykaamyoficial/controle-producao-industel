"""Volume para os testes de relatorios: clona uma proposta direto no banco (criar 200 pela API estoura o tempo)."""

from __future__ import annotations

import asyncio

from sqlalchemy import insert, select

from api.app.database.session import get_sessionmaker
from api.app.modules.proposals.models import Proposal, ProposalItem
from api.app.modules.proposals.number_key import canonical_proposal_key


def clone_proposal(proposal_id: int, numbers: list[str]) -> None:
    async def go():
        async with get_sessionmaker()() as session:
            base = dict((await session.execute(select(Proposal.__table__).where(Proposal.id == proposal_id))).mappings().one())
            items = [dict(row) for row in (await session.execute(select(ProposalItem.__table__).where(ProposalItem.proposal_id == proposal_id))).mappings()]
            base.pop("id")
            rows = [{**base, "proposal_number": number, "proposal_number_key": canonical_proposal_key(number)} for number in numbers]
            ids = (await session.execute(insert(Proposal.__table__).returning(Proposal.__table__.c.id), rows)).scalars().all()
            await session.execute(insert(ProposalItem.__table__), [{**{k: v for k, v in item.items() if k != "id"}, "proposal_id": new_id} for new_id in ids for item in items])
            await session.commit()

    asyncio.run(go())
