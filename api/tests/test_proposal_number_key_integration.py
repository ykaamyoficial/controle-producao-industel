from __future__ import annotations

import asyncio
import os
import unittest
from pathlib import Path

from alembic import command
from alembic.config import Config
from sqlalchemy import select, text

from api.app.core.config import get_settings
from api.app.database.session import dispose_engine, get_engine, get_sessionmaker
from api.app.modules.proposals.models import Proposal

from api.tests.test_proposals_integration import TEST_DATABASE_URL, _alembic_config, _integration_enabled

ROOT = Path(__file__).resolve().parents[2]

NUMBERS = ["CP05252", "CP 5252x", "CP 05530", "CP05530", "CP 05493-1", "CP05277-P1", "5252", "sem numero"]
EXPECTED = ["CP5252", "CP5252X", "CP5530", "CP5530", "CP5493-1", "CP5277-P1", "CP5252", ""]


@unittest.skipUnless(_integration_enabled(), "PostgreSQL integration tests require APP_ENV=test and POSTGRES_TEST_DATABASE_URL.")
class ProposalNumberKeyIntegrationTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.previous = {"DATABASE_URL": os.environ.get("DATABASE_URL"), "APP_ENV": os.environ.get("APP_ENV"), "SECRET_KEY": os.environ.get("SECRET_KEY")}
        os.environ["APP_ENV"] = "test"
        os.environ["DATABASE_URL"] = TEST_DATABASE_URL
        os.environ["SECRET_KEY"] = os.environ.get("SECRET_KEY") or "proposal-integration-secret-key-more-than-32"
        get_settings.cache_clear()
        get_engine.cache_clear()
        command.downgrade(_alembic_config(), "base")
        command.upgrade(_alembic_config(), "head")

    @classmethod
    def tearDownClass(cls):
        command.upgrade(_alembic_config(), "head")
        asyncio.run(dispose_engine())
        for key, value in cls.previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        get_settings.cache_clear()
        get_engine.cache_clear()

    async def _sql(self, statement: str, params: dict | None = None):
        async with get_engine().begin() as conn:
            result = await conn.execute(text(statement), params or {})
            return result.all() if result.returns_rows else None

    def test_backfill_index_and_downgrade_roundtrip(self):
        config = _alembic_config()
        command.downgrade(config, "20261109_0047")
        asyncio.run(self._sql("DELETE FROM proposals"))
        for i, number in enumerate(NUMBERS):
            asyncio.run(self._sql("INSERT INTO proposals (proposal_number, customer_name) VALUES (:n, 'Cliente')", {"n": number}))
        command.upgrade(config, "head")

        rows = asyncio.run(self._sql("SELECT proposal_number, proposal_number_key FROM proposals ORDER BY id"))
        self.assertEqual([row[1] for row in rows], EXPECTED)
        indexes = asyncio.run(self._sql("SELECT indexdef FROM pg_indexes WHERE indexname = 'ix_proposals_proposal_number_key'"))
        self.assertEqual(len(indexes), 1)
        self.assertNotIn("UNIQUE", indexes[0][0].upper())
        # CP 05530 e CP05530 coexistem (duplicata real, chave igual, sem unique)
        self.assertEqual(asyncio.run(self._sql("SELECT count(*) FROM proposals WHERE proposal_number_key = 'CP5530'"))[0][0], 2)

        command.downgrade(config, "20261109_0047")
        columns = asyncio.run(self._sql("SELECT column_name FROM information_schema.columns WHERE table_name = 'proposals' AND column_name = 'proposal_number_key'"))
        self.assertEqual(columns, [])
        self.assertEqual(asyncio.run(self._sql("SELECT count(*) FROM pg_indexes WHERE indexname = 'ix_proposals_proposal_number_key'"))[0][0], 0)
        self.assertEqual(asyncio.run(self._sql("SELECT count(*) FROM proposals"))[0][0], len(NUMBERS))

        command.upgrade(config, "head")
        rows = asyncio.run(self._sql("SELECT proposal_number_key FROM proposals ORDER BY id"))
        self.assertEqual([row[0] for row in rows], EXPECTED)
        asyncio.run(self._sql("DELETE FROM proposals"))

    def test_orm_keeps_key_on_insert_and_rename(self):
        command.upgrade(_alembic_config(), "head")

        async def scenario():
            async with get_sessionmaker()() as session:
                await session.execute(text("DELETE FROM proposals"))
                proposal = Proposal(proposal_number="cp 05252", customer_name="Cliente")
                session.add(proposal)
                await session.commit()
                self.assertEqual(proposal.proposal_number_key, "CP5252")
                child = Proposal(proposal_number=f"{proposal.proposal_number}-1", customer_name="Cliente")
                session.add(child)
                await session.commit()
                self.assertEqual(child.proposal_number_key, "CP5252-1")
                # mesmo caminho do sync (_apply_proposal usa setattr)
                setattr(proposal, "proposal_number", "CP 06000")
                await session.commit()
                stored = (await session.execute(select(Proposal.proposal_number_key).where(Proposal.id == proposal.id))).scalar_one()
                self.assertEqual(stored, "CP6000")
                await session.execute(text("DELETE FROM proposals"))
                await session.commit()

        asyncio.run(scenario())


if __name__ == "__main__":
    unittest.main()
