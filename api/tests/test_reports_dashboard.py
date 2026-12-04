"""Painel Geral calculado no servidor (F4a-T8)."""

from __future__ import annotations

import unittest
from datetime import timedelta

from api.app.modules.logistics.calendar_rules import local_today
from api.tests._reports_support import clone_proposal
from api.tests._warehouse_support import WarehouseApiTestCase, _integration_enabled

URL = "/api/v1/reports/dashboard"


@unittest.skipUnless(_integration_enabled(), "PostgreSQL integration tests require APP_ENV=test and POSTGRES_TEST_DATABASE_URL.")
class ReportsDashboardTests(WarehouseApiTestCase):
    def _painel(self, headers=None):
        response = self._request("GET", URL, headers)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def _linhas(self, source, key, headers=None):
        return self._request("GET", f"{URL}/rows", headers, params={"source": source, "key": key})

    def _numeros(self, source, key):
        response = self._linhas(source, key)
        self.assertEqual(response.status_code, 200, response.text)
        return [row["proposal_number"] for row in response.json()]

    def test_numeros_prazos_e_linhas(self):
        hoje = local_today()
        self._make("P-VENC", deadline_date=hoje - timedelta(days=1), current_status="EM_PRODUCAO")
        self._make("P-HOJE", deadline_date=hoje, current_status="EM_PRODUCAO")
        self._make("P-SEMANA", deadline_date=hoje + timedelta(days=7), current_status="EM_PRODUCAO", customer_name="Alfa")
        self._make("P-LONGE", deadline_date=hoje + timedelta(days=8), current_status="CANCELADA")
        self._make("P-ENT", deadline_date=hoje - timedelta(days=9), current_status="ENTREGUE")
        corpo = self._painel()
        numeros = {m["key"]: m["value"] for m in corpo["metrics"]}
        self.assertEqual(list(numeros), ["ativas", "vencidos", "proximos_7_dias", "producao", "galvanizacao", "expedicao", "entregues"])
        self.assertEqual((numeros["ativas"], numeros["vencidos"], numeros["proximos_7_dias"], numeros["entregues"]), (3, 1, 1, 1))
        self.assertEqual({d["key"]: d["value"] for d in corpo["deadlines"]}, {"vencidos": 1, "hoje": 1, "proximos_7_dias": 1, "no_prazo": 0, "entregues": 1})
        self.assertEqual({s["key"]: (s["label"], s["value"]) for s in corpo["statuses"]}, {"EM_PRODUCAO": ("Em produção", 3), "CANCELADA": ("Cancelada", 1)})
        self.assertEqual([a["key"] for a in corpo["areas"]], ["producao", "galvanizacao", "expedicao", "fiscal"])
        self.assertEqual(corpo["focus"], "Foco operacional: sem filas operacionais. Alertas: 1 vencida(s), 1 vencendo em 7 dias.")
        self.assertEqual(self._numeros("deadline", "hoje"), ["P-HOJE"])
        self.assertEqual(self._numeros("metric", "ativas"), ["P-SEMANA", "P-HOJE", "P-VENC"])  # cliente, depois numero
        self.assertEqual(self._numeros("status", "CANCELADA"), ["P-LONGE"])
        self.assertEqual(self._numeros("metric", "entregues"), ["P-ENT"])
        linha = self._linhas("deadline", "hoje").json()[0]
        self.assertEqual((linha["location"], linha["status_label"], linha["date"]), ("Controle geral", "Em produção", hoje.isoformat()))
        for source, key in (("metric", "pend_remanejadas"), ("area", "ativas"), ("deadline", "ontem"), ("status", "NAO_EXISTE"), ("outro", "x")):
            self.assertEqual(self._linhas(source, key).status_code, 422, (source, key))

    def test_filas_de_area_e_retirada_pelo_cliente(self):
        producao = self._make("F-PROD")
        response = self._request("POST", f"/api/v1/proposals/{producao}/status", json={"version": 1, "to_area": "PRODUCAO", "to_status": "LIBERADO_PRODUCAO", "reason": "Liberacao"})
        self.assertEqual(response.status_code, 200, response.text)
        pronta = response.json()
        outra = self._make("F-GAL", items=2)
        liberada = self._request("POST", f"/api/v1/proposals/{outra}/status", json={"version": 1, "to_area": "PRODUCAO", "to_status": "LIBERADO_PRODUCAO", "reason": "Liberacao"}).json()
        iniciada = self._request("POST", f"/api/v1/production/proposals/{outra}/start", json={"version": liberada["version"]}).json()
        self.assertEqual(self._request("POST", f"/api/v1/production/proposals/{outra}/complete-items", json={"version": iniciada["version"]}).status_code, 200)
        self.assertEqual(pronta["id"], producao)

        corpo = self._painel()
        numeros = {m["key"]: m["value"] for m in corpo["metrics"]}
        self.assertEqual((numeros["producao"], numeros["galvanizacao"], numeros["expedicao"]), (1, 1, 0))  # 2 itens, 1 proposta
        areas = {a["key"]: a["value"] for a in corpo["areas"]}
        self.assertEqual((areas["producao"], areas["galvanizacao"], areas["fiscal"]), (1, 1, 2))
        self.assertIn("maior fila em Produção (1)", corpo["focus"])
        self.assertEqual(self._numeros("area", "producao"), ["F-PROD"])
        self.assertEqual(self._numeros("metric", "galvanizacao"), ["F-GAL"])
        self.assertEqual(self._numeros("metric", "expedicao"), [])
        self.assertEqual(self._numeros("area", "fiscal"), ["F-GAL", "F-PROD"])
        self.assertEqual(self._linhas("area", "fiscal").json()[0]["location"], "Fiscal")

        self._retirar_nf(producao)
        corpo = self._painel()
        self.assertEqual(next(m for m in corpo["metrics"] if m["key"] == "ativas")["value"], 1)
        self.assertEqual(sum(s["value"] for s in corpo["statuses"]), 1)

    def _retirar_nf(self, proposal_id):
        import asyncio

        from sqlalchemy import update

        from api.app.database.session import get_sessionmaker
        from api.app.modules.proposals.models import FiscalRecord

        async def go():
            async with get_sessionmaker()() as session:
                await session.execute(update(FiscalRecord).where(FiscalRecord.proposal_id == proposal_id).values(fiscal_situation="NF_RETIRADA_CLIENTE"))
                await session.commit()

        asyncio.run(go())

    def test_sem_permissao_de_area_nao_quebra(self):
        u = self._seed_user("geral", ["proposals.view"])
        corpo = self._painel(u)
        numeros = {m["key"]: m["value"] for m in corpo["metrics"]}
        self.assertEqual([numeros[k] for k in ("producao", "galvanizacao", "expedicao")], [None, None, None])
        self.assertEqual(numeros["ativas"], 0)
        self.assertEqual({a["value"] for a in corpo["areas"]}, {None})
        self.assertIn("filas sem permissao de acesso", corpo["focus"])
        for source, key in (("metric", "producao"), ("metric", "galvanizacao"), ("area", "expedicao"), ("area", "fiscal")):
            self.assertEqual(self._linhas(source, key, u).status_code, 403, key)
        self.assertEqual(self._linhas("metric", "ativas", u).status_code, 200)

    def test_sem_proposals_view_403(self):
        u = self._seed_user("prod", ["production.view"])
        self.assertEqual(self.client.get(URL, headers=u).status_code, 403)
        self.assertEqual(self._linhas("metric", "producao", u).status_code, 403)

    def test_conta_mais_de_200(self):
        primeira = self._make("M-000")
        clone_proposal(primeira, [f"M-{i:03d}" for i in range(1, 205)])
        corpo = self._painel()
        self.assertEqual(next(m for m in corpo["metrics"] if m["key"] == "ativas")["value"], 205)
        self.assertEqual(len(self._numeros("metric", "ativas")), 205)


if __name__ == "__main__":
    unittest.main()
