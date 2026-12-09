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
        pid = response.json()["id"]
        asyncio.run(self._set(pid, area, status, deadline, cancelled, completed))
        return pid

    async def _adopt(self, child_id, parent_id):
        async with get_engine().begin() as conn:
            await conn.execute(text("UPDATE proposals SET parent_proposal_id=:p, partial_number=1 WHERE id=:c"), {"p": parent_id, "c": child_id})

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
        self.assertEqual(body["sem_etapa"], 1)  # a cancelada
        self.assertEqual(body["total"], 7)
        self.assertEqual(body["atrasadas"], 1)
        self.assertEqual(body["vencem_7d"], 2)

    def test_counts_respect_search_filter(self):
        self._seed()
        body = self.client.get("/api/v1/proposals/stage-counts?search=CP10002", headers=self.headers).json()
        self.assertEqual(body["stages"]["em_producao"], 1)
        self.assertEqual(body["total"], 1)
        self.assertEqual(body["sem_etapa"], 0)
        self.assertEqual(body["atrasadas"], 1)
        self.assertEqual(body["vencem_7d"], 0)
        by_area = self.client.get("/api/v1/proposals/stage-counts?current_area=PRODUCAO", headers=self.headers).json()
        self.assertEqual(by_area["total"], 2)

    def test_total_matches_list_all_tab_and_each_stage(self):
        self._seed()
        self._make("CP10008", area="ALMOXARIFADO")  # area desconhecida: sem etapa, mas na lista "Todas"
        for query in ("", "search=CP1000", "current_area=PRODUCAO", "is_cancelled=false"):
            counts = self.client.get(f"/api/v1/proposals/stage-counts?{query}", headers=self.headers).json()
            listed = self.client.get(f"/api/v1/proposals?{query}&limit=200", headers=self.headers).json()
            self.assertEqual(counts["total"], listed["total"], query)
            self.assertEqual(sum(counts["stages"].values()) + counts["sem_etapa"], counts["total"], query)
            for name, n in counts["stages"].items():
                self.assertEqual(self.client.get(f"/api/v1/proposals?{query}&stage={name}", headers=self.headers).json()["total"], n, (query, name))
        counts = self.client.get("/api/v1/proposals/stage-counts", headers=self.headers).json()
        self.assertEqual(counts["sem_etapa"], 2)  # cancelada + area desconhecida

    def test_child_is_not_counted_separately(self):
        mother = self._make("CP10010", area="PRODUCAO", status="INICIADO")
        child = self._make("CP10011", area="EXPEDICAO", status="EM_SEPARACAO")
        asyncio.run(self._adopt(child, mother))
        body = self.client.get("/api/v1/proposals/stage-counts", headers=self.headers).json()
        # shortcut documentado: conta so na etapa da mae
        self.assertEqual(body["stages"]["em_producao"], 1)
        self.assertEqual(body["stages"]["em_expedicao"], 0)
        self.assertEqual(body["total"], 1)

    def test_delivered_by_completed_flag_or_status_even_in_production_area(self):
        self._make("CP10020", area="PRODUCAO", status="INICIADO", completed=True)
        self._make("CP10021", area="PRODUCAO", status="ENTREGUE")
        body = self.client.get("/api/v1/proposals/stage-counts", headers=self.headers).json()
        self.assertEqual(body["stages"]["entregue"], 2)
        self.assertEqual(body["stages"]["em_producao"], 0)

    def test_stage_counts_invalid_param_is_422(self):
        self.assertEqual(self.client.get("/api/v1/proposals/stage-counts?is_partial=x", headers=self.headers).status_code, 422)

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

    def test_list_item_stage_matches_filter_and_counts_including_cancelled_by_status_only(self):
        self._seed()
        self._make("CP10008", area="ALMOXARIFADO")  # area desconhecida
        self._make("CP10009", area="PRODUCAO", status="CANCELADA")  # cancelada so pelo status, flag falsa
        items = self.client.get("/api/v1/proposals?limit=200", headers=self.headers).json()["items"]
        got = {i["proposal_number"]: i["stage"] for i in items}
        self.assertEqual(got["CP10001"], "aguardando_liberacao")
        self.assertEqual(got["CP10006"], "entregue")
        for number in ("CP10007", "CP10008", "CP10009"):
            self.assertIsNone(got[number], number)
        counts = self.client.get("/api/v1/proposals/stage-counts", headers=self.headers).json()
        self.assertEqual(counts["sem_etapa"], 3)
        for name, n in counts["stages"].items():
            filtered = self.client.get(f"/api/v1/proposals?stage={name}&limit=200", headers=self.headers).json()["items"]
            self.assertEqual(len(filtered), n, name)
            self.assertEqual({i["stage"] for i in filtered}, {name} if n else set(), name)
            self.assertEqual(sum(1 for v in got.values() if v == name), n, name)

    def test_stage_counts_denied_without_permission(self):
        operator = asyncio.run(self._operator_headers())
        self.assertEqual(self.client.get("/api/v1/proposals/stage-counts", headers=operator).status_code, 403)
        self.assertEqual(self.client.get("/api/v1/proposals?stage=em_producao", headers=operator).status_code, 403)
        self.assertEqual(self.client.get("/api/v1/proposals/stage-counts").status_code, 401)
