"""Controle Geral: contagem por etapa e filtros de etapa/prazo (integracao PostgreSQL)."""
from __future__ import annotations

import asyncio
import os
import unittest
from datetime import timedelta

from fastapi.testclient import TestClient
from sqlalchemy import text

from api.app.database.session import get_engine
from api.app.main import create_app
from api.app.modules.proposals.service import _today_local
from api.tests import test_proposals_integration as _base_module
from api.tests.test_proposals_integration import _proposal_payload, _integration_enabled


@unittest.skipUnless(_integration_enabled(), "PostgreSQL integration tests require APP_ENV=test and POSTGRES_TEST_DATABASE_URL.")
class ProposalStageCountsTests(unittest.TestCase):
    setUpClass = classmethod(_base_module.ProposalsIntegrationTests.setUpClass.__func__)
    tearDownClass = classmethod(_base_module.ProposalsIntegrationTests.tearDownClass.__func__)
    _seed_admin = _base_module.ProposalsIntegrationTests._seed_admin
    _headers = _base_module.ProposalsIntegrationTests._headers
    _operator_headers = _base_module.ProposalsIntegrationTests._operator_headers

    def setUp(self):
        asyncio.run(self._seed_admin())
        self.client = TestClient(create_app())
        self.headers = self._headers()
        self.today = _today_local()

    def _make(self, number, *, area="CONTROLE_GERAL", status="AGUARDANDO_LIBERACAO", deadline=None, cancelled=False, completed=False):
        response = self.client.post("/api/v1/proposals", json=_proposal_payload(number), headers=self.headers)
        self.assertEqual(response.status_code, 201)
        asyncio.run(self._set(response.json()["id"], area, status, deadline, cancelled, completed))

    async def _set(self, pid, area, status, deadline, cancelled, completed):
        async with get_engine().begin() as conn:
            await conn.execute(
                text("UPDATE proposals SET current_area=:a, current_status=:s, deadline_date=:d, is_cancelled=:c, is_completed=:f WHERE id=:id"),
                {"a": area, "s": status, "d": deadline, "c": cancelled, "f": completed, "id": pid},
            )

    def _seed(self):
        t = self.today
        self._make("CP10001")  # aguardando, sem prazo
        self._make("CP10002", area="PRODUCAO", status="INICIADO", deadline=t - timedelta(days=1))  # atrasada
        self._make("CP10003", area="PRODUCAO", status="INICIADO", deadline=t)  # hoje: nao atrasada, vence
        self._make("CP10004", area="GALVANIZACAO", status="ENVIADO_GALVANIZACAO", deadline=t + timedelta(days=7))  # vence (limite)
        self._make("CP10005", area="EXPEDICAO", status="EM_SEPARACAO", deadline=t + timedelta(days=8))  # fora
        self._make("CP10006", area="FINALIZADO", status="ENTREGUE", deadline=t - timedelta(days=30), completed=True)  # entregue: nunca atrasada
        self._make("CP10007", area="CONTROLE_GERAL", status="CANCELADA", deadline=t - timedelta(days=2), cancelled=True)  # cancelada: fora

    def test_counts_by_stage_and_deadline_edges(self):
        self._seed()
        body = self.client.get("/api/v1/proposals/stage-counts", headers=self.headers).json()
        self.assertEqual(
            body["stages"],
            {"aguardando_liberacao": 1, "em_producao": 2, "em_galvanizacao": 1, "em_expedicao": 1, "entregue": 1},
        )
        self.assertEqual(body["total"], 6)
        self.assertEqual(body["atrasadas"], 1)
        self.assertEqual(body["vencem_7d"], 2)

    def test_counts_respect_search_filter(self):
        self._seed()
        body = self.client.get("/api/v1/proposals/stage-counts?search=CP10002", headers=self.headers).json()
        self.assertEqual(body["stages"]["em_producao"], 1)
        self.assertEqual(body["total"], 1)
        self.assertEqual(body["atrasadas"], 1)
        self.assertEqual(body["vencem_7d"], 0)
        by_area = self.client.get("/api/v1/proposals/stage-counts?current_area=PRODUCAO", headers=self.headers).json()
        self.assertEqual(by_area["total"], 2)

    def test_list_filters_by_stage_and_deadline(self):
        self._seed()

        def numbers(query):
            response = self.client.get(f"/api/v1/proposals?{query}&sort_by=proposal_number&sort_dir=asc", headers=self.headers)
            self.assertEqual(response.status_code, 200)
            return [item["proposal_number"] for item in response.json()["items"]]

        self.assertEqual(numbers("stage=em_producao"), ["CP10002", "CP10003"])
        self.assertEqual(numbers("stage=entregue"), ["CP10006"])
        self.assertEqual(numbers("stage=aguardando_liberacao"), ["CP10001"])  # cancelada nao entra
        self.assertEqual(numbers("deadline=atrasadas"), ["CP10002"])
        self.assertEqual(numbers("deadline=vence_7d"), ["CP10003", "CP10004"])
        self.assertEqual(numbers("deadline=vence_7d&stage=em_producao"), ["CP10003"])
        self.assertEqual(self.client.get("/api/v1/proposals?stage=xx", headers=self.headers).status_code, 422)
        self.assertEqual(self.client.get("/api/v1/proposals?deadline=xx", headers=self.headers).status_code, 422)

    def test_stage_counts_denied_without_permission(self):
        operator = asyncio.run(self._operator_headers())
        self.assertEqual(self.client.get("/api/v1/proposals/stage-counts", headers=operator).status_code, 403)
        self.assertEqual(self.client.get("/api/v1/proposals?stage=em_producao", headers=operator).status_code, 403)
        self.assertEqual(self.client.get("/api/v1/proposals/stage-counts").status_code, 401)
