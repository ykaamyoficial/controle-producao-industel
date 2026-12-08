"""Fase 0 (diagnostico): listas de Expedicao/Fiscal sem escrita em GET.

Parte 1 (caracterizacao): contrato HTTP de ordenacao, filtro, paginacao e
indicadores -- passa igual antes e depois da otimizacao.
Parte 2: os GET nao gravam; derivados (ExpeditionItem/FiscalRecord) nascem na
escrita e/ou no backfill idempotente.
"""

from __future__ import annotations

import asyncio
import json
import os
import unittest
from datetime import UTC, datetime, timedelta

from alembic import command
from fastapi.testclient import TestClient
from sqlalchemy import event, select, text, update

from api.app.core.config import get_settings
from api.app.database.session import dispose_engine, get_engine, get_sessionmaker
from api.app.main import create_app
from api.app.modules.auth.models import Permission, Role, User
from api.app.modules.auth.permissions import ADMIN_PERMISSION_CODES
from api.app.modules.auth.security import hash_password
from api.app.modules.auth.tokens import utcnow
from api.app.modules.proposals.models import FiscalRecord
from api.tests.test_proposals_integration import (
    TEST_DATABASE_URL,
    _alembic_config,
    _integration_enabled,
    _item_payload,
    _proposal_payload,
)

TRUNCATE = "TRUNCATE TABLE security_events, auth_sessions, fiscal_events, fiscal_invoice_items, fiscal_invoices, fiscal_items, fiscal_records, expedition_events, expedition_items, galvanization_load_events, galvanization_load_items, galvanization_loads, proposal_events, proposal_items, proposals, sync_runs, role_permissions, user_roles, users, roles RESTART IDENTITY CASCADE"

EXPECTED_EXPEDITION_ORDER = ["EXP-E", "EXP-A", "EXP-B", "EXP-C"]
EXPECTED_FISCAL_ORDER = ["EXP-D", "EXP-E", "EXP-A", "EXP-B", "EXP-F", "EXP-C"]
EXPECTED_FISCAL_BY_STATUS = {
    "FALTA_EMITIR_NOTA_FISCAL": ["EXP-D", "EXP-E", "EXP-A", "EXP-F"],
    "NOTA_FISCAL_PARCIAL": ["EXP-B"],
    "NOTA_FISCAL_EMITIDA": ["EXP-C"],
}
EXPECTED_FISCAL_BY_SITUATION = {
    "PENDENCIA_FISCAL_CRITICA": ["EXP-D"],
    "DISPONIVEL_PARA_EMISSAO": ["EXP-E", "EXP-A"],
    "NF_PARCIAL": ["EXP-B"],
    "CP_EM_PROCESSAMENTO": ["EXP-F"],
    "NF_EMITIDA": ["EXP-C"],
    "NF_RETIRADA_CLIENTE": [],
}
EXPECTED_FISCAL_SEARCH_BETA = ["EXP-E", "EXP-B"]
EXPECTED_INDICATORS = {
    "falta_emitir": 4, "nf_parcial": 1, "nf_emitida": 1, "pendencia_critica": 1, "entregues_sem_nf": 1,
    "peso_pendente": "45.5000", "peso_faturado": "10.5000", "mais_7_dias_sem_emissao": 0,
}
EXPECTED_INDICATOR_ROWS = {
    "falta_emitir": ["EXP-A", "EXP-D", "EXP-E", "EXP-F"],
    "nf_parcial": ["EXP-B"],
    "nf_emitida": ["EXP-C"],
    "pendencia_critica": ["EXP-D"],
    "mais_7_dias_sem_emissao": [],
    "peso_pendente": ["EXP-A", "EXP-B", "EXP-D", "EXP-E", "EXP-F"],
    "peso_faturado": ["EXP-B", "EXP-C"],
}
EXPECTED_EXPEDITION_ORDER_AFTER_WIPE = EXPECTED_EXPEDITION_ORDER


@unittest.skipUnless(_integration_enabled(), "PostgreSQL integration tests require APP_ENV=test and POSTGRES_TEST_DATABASE_URL.")
class ExpeditionFiscalReadPathTests(unittest.TestCase):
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
        # Nao deixar fiscal_items/proposals para a proxima classe de integracao
        # (o downgrade para base de 20260811_0016 recusa linhas com peso nulo).
        async def _cleanup():
            async with get_engine().begin() as conn:
                await conn.execute(text(TRUNCATE))

        asyncio.run(_cleanup())
        command.upgrade(_alembic_config(), "head")
        asyncio.run(dispose_engine())
        for key, value in cls.previous.items():
            if value is None:
                os.environ.pop(key, None)
            else:
                os.environ[key] = value
        get_settings.cache_clear()
        get_engine.cache_clear()

    def setUp(self):
        asyncio.run(self._seed_admin())
        self.client = TestClient(create_app())
        self.headers = self._headers()

    async def _seed_admin(self):
        engine = get_engine()
        async with engine.begin() as conn:
            await conn.execute(text(TRUNCATE))
        async with get_sessionmaker()() as session:
            permissions = (await session.execute(select(Permission).where(Permission.code.in_(ADMIN_PERMISSION_CODES)))).scalars().all()
            role = Role(code="admin", name="Administrador", active=True, system_role=True)
            role.permissions.extend(permissions)
            user = User(username="admin", display_name="Administrador", password_hash=hash_password("Senha forte proposta 123"), active=True, is_superuser=True, password_changed_at=utcnow())
            user.roles.append(role)
            session.add(user)
            await session.commit()

    def _headers(self):
        login = self.client.post("/api/v1/auth/login", json={"username": "admin", "password": "Senha forte proposta 123"})
        return {"Authorization": f"Bearer {login.json()['access_token']}"}

    # ---- helpers de cenario -------------------------------------------------
    def _post(self, url, body):
        response = self.client.post(url, json=body, headers=self.headers)
        self.assertLess(response.status_code, 300, response.text)
        return response.json()

    def _create(self, number, items=None, customer="Cliente"):
        payload = _proposal_payload(number, items)
        payload["customer_name"] = customer
        return self._post("/api/v1/proposals", payload)

    def _ready(self, number, items=None, customer="Cliente"):
        proposal = self._create(number, items, customer)
        released = self._post(f"/api/v1/proposals/{proposal['id']}/status", {"version": proposal["version"], "to_area": "PRODUCAO", "to_status": "LIBERADO_PRODUCAO", "reason": "Liberacao"})
        started = self._post(f"/api/v1/production/proposals/{proposal['id']}/start", {"version": released["version"]})
        done = self._post(f"/api/v1/production/proposals/{proposal['id']}/complete-items", {"version": started["version"]})
        self.assertEqual(done["current_area"], "EXPEDICAO")
        return done

    def _build_scenario(self):
        def no_galv(n, q="2.0000"):
            return _item_payload(n, requires_galvanization=False, quantity=q)

        ids = {}
        ids["A"] = self._ready("EXP-A", [no_galv("1")], "Alfa Ltda")["id"]
        b = self._ready("EXP-B", [no_galv("1"), no_galv("2", "4.0000")], "Beta Industria")
        ids["B"] = b["id"]
        self._post(f"/api/v1/shipping/proposals/{b['id']}/start-separation", {"version": b["version"]})
        c = self._ready("EXP-C", [no_galv("1")], "Gama SA")
        ids["C"] = c["id"]
        started = self._post(f"/api/v1/shipping/proposals/{c['id']}/start-separation", {"version": c["version"]})
        self._post(f"/api/v1/shipping/proposals/{c['id']}/separate-items", {"version": started["version"]})
        d = self._ready("EXP-D", [no_galv("1")], "Delta SA")
        ids["D"] = d["id"]
        started = self._post(f"/api/v1/shipping/proposals/{d['id']}/start-separation", {"version": d["version"]})
        separated = self._post(f"/api/v1/shipping/proposals/{d['id']}/separate-items", {"version": started["version"]})
        self._post(f"/api/v1/shipping/proposals/{d['id']}/deliver-items", {"version": separated["version"]})
        ids["E"] = self._ready("EXP-E", [no_galv("1")], "Beta Comercio")["id"]
        ids["F"] = self._create("EXP-F", [no_galv("1")], "Foxtrot")["id"]
        # Fiscal: NF total em C, NF parcial em B.
        records = {row["proposal_number"]: row for row in self._fiscal_list(limit=200)["items"]}
        self._post(f"/api/v1/fiscal/records/{records['EXP-C']['id']}/invoices", {"version": records["EXP-C"]["version"], "invoice_number": "1001", "series": "1"})
        detail = self.client.get(f"/api/v1/fiscal/records/{records['EXP-B']['id']}", headers=self.headers).json()
        first = sorted(detail["items"], key=lambda row: row["item_number"])[0]
        self._post(
            f"/api/v1/fiscal/records/{records['EXP-B']['id']}/invoices",
            {"version": detail["version"], "invoice_number": "1002", "series": "1", "items": [{"fiscal_item_id": first["id"], "quantity": "1.0000", "weight": None}]},
        )
        return ids

    def _shipping_list(self, **params):
        response = self.client.get("/api/v1/shipping/proposals", params=params, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def _shipping_items(self, **params):
        response = self.client.get("/api/v1/shipping/items", params=params, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def _fiscal_list(self, **params):
        response = self.client.get("/api/v1/fiscal/records", params=params, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def _nums(self, payload):
        return [row["proposal_number"] for row in payload["items"]]

    def _set_fiscal(self, proposal_id, **campos):
        async def go():
            async with get_sessionmaker()() as session:
                await session.execute(update(FiscalRecord).where(FiscalRecord.proposal_id == proposal_id).values(**campos))
                await session.commit()

        asyncio.run(go())

    def test_lista_expedicao_filtra_por_status(self):
        self._build_scenario()
        todas = self._shipping_list(limit=200)["items"]
        for status in {linha["shipping_status"] for linha in todas}:
            corpo = self._shipping_list(limit=200, status=status)
            esperado = [linha["proposal_number"] for linha in todas if linha["shipping_status"] == status]
            self.assertEqual([linha["proposal_number"] for linha in corpo["items"]], esperado)
            self.assertEqual(corpo["total"], len(esperado))
        self.assertEqual(self._shipping_list(status="INEXISTENTE")["total"], 0)

    def test_fiscal_filtros_novos(self):
        ids = self._build_scenario()
        self.assertEqual(self._nums(self._fiscal_list(proposal_id=ids["A"])), ["EXP-A"])
        self.assertEqual(self._nums(self._fiscal_list(critical=True)), ["EXP-D"])
        self.assertEqual(self._nums(self._fiscal_list(customer="beta")), ["EXP-E", "EXP-B"])
        self.assertEqual(self._nums(self._fiscal_list(customer="%")), [])
        self.assertEqual(self._fiscal_list(project="inexistente_")["total"], 0)
        antiga = datetime.now(UTC).date() - timedelta(days=8)
        self._set_fiscal(ids["A"], entry_date=antiga)
        self._set_fiscal(ids["C"], fiscal_situation="NF_RETIRADA_CLIENTE")
        self.assertEqual(self._nums(self._fiscal_list(older_than_7_days=True)), ["EXP-A"])
        self.assertEqual(self._nums(self._fiscal_list(entry_date=antiga.isoformat())), ["EXP-A"])
        self.assertEqual(self._nums(self._fiscal_list(date_to=antiga.isoformat())), ["EXP-A"])
        self.assertNotIn("EXP-A", self._nums(self._fiscal_list(date_from=(antiga + timedelta(days=1)).isoformat())))
        sem_retiradas = self._fiscal_list(exclude_withdrawn=True, limit=200)
        self.assertNotIn("EXP-C", self._nums(sem_retiradas))
        self.assertEqual(sem_retiradas["total"], 5)

    def _relatorio(self, tipo, **params):
        return self.client.get(f"/api/v1/reports/fiscal/{tipo}", params=params, headers=self.headers)

    def _corpo(self, tipo, **params):
        response = self._relatorio(tipo, **params)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_rel_pendentes_e_por_cliente(self):
        self._build_scenario()
        pend = self._corpo("PENDENTES")
        self.assertEqual(sorted(r["proposta"] for r in pend["rows"]), ["EXP-A", "EXP-D", "EXP-E", "EXP-F"])
        critica = next(r for r in pend["rows"] if r["proposta"] == "EXP-D")
        self.assertEqual((critica["alerta"], critica["status_fiscal"]), ("Pendência Fiscal Crítica | Entregue sem NF", "Falta emitir NF"))
        self.assertEqual(next(r for r in pend["rows"] if r["proposta"] == "EXP-F")["alerta"], "Sem alerta")
        self.assertTrue(critica["peso_pendente"].endswith(" kg"))
        self.assertEqual([c["title"] for c in pend["cards"]], ["NF pendente", "NF parcial", "NF emitida", "Pendencia critica", "+7 dias sem emissão", "Peso conhecido pendente"])
        self.assertEqual([c["value"] for c in pend["cards"]], ["4", "1", "1", "1", "0", "28"])
        self.assertTrue(all(c["row_indexes"] == [] for c in pend["cards"]))
        cli = self._corpo("POR_CLIENTE")
        self.assertEqual(sum(int(r["propostas"]) for r in cli["rows"]), 6)
        self.assertEqual(sum(int(r["falta_emitir"]) for r in cli["rows"]), 4)
        self.assertEqual(cli["cards"][-1]["value"], "45.5")
        periodo = self._corpo("POR_PERIODO")
        self.assertEqual([(r["periodo"], r["propostas"]) for r in periodo["rows"]], [(datetime.now(UTC).strftime("%m/%Y"), 6)])

    def test_rel_itens_emissoes_filtro_e_tipo_invalido(self):
        ids = self._build_scenario()
        self.assertEqual({r["numero_controle"] for r in self._corpo("EMISSOES")["rows"]}, {"1001", "1002"})
        itens = self._corpo("ITENS_PENDENTES")["rows"]
        self.assertTrue(itens)
        self.assertTrue(all(r["status_item_fiscal"] != "Faturado" for r in itens))
        self.assertEqual(self._corpo("PENDENTES", customer="beta")["total"], 1)
        self.assertEqual(self._corpo("PENDENTES", status="NOTA_FISCAL_EMITIDA")["total"], 4)  # o tipo manda no status
        self.assertEqual([r["proposta"] for r in self._corpo("CRITICAS")["rows"]], ["EXP-D"])
        self.assertEqual(self._corpo("ENTREGUES_SEM_NF", customer="beta")["total"], 0)
        self.assertEqual(self._corpo("EMITIDAS", alert="critica")["total"], 0)
        antiga = datetime.now(UTC).date() - timedelta(days=40)
        self._set_fiscal(ids["A"], entry_date=antiga)
        self.assertEqual([r["proposta"] for r in self._corpo("MAIS_7_DIAS")["rows"]], ["EXP-A"])
        self.assertEqual([r["proposta"] for r in self._corpo("PENDENTES", date_to=antiga.isoformat())["rows"]], ["EXP-A"])
        periodos = [r["periodo"] for r in self._corpo("POR_PERIODO")["rows"]]
        self.assertEqual(periodos, [antiga.strftime("%m/%Y"), datetime.now(UTC).strftime("%m/%Y")])
        self.assertEqual(self._relatorio("NAO_EXISTE").status_code, 404)
        self.assertEqual(self._relatorio("PENDENTES", alert="outro").status_code, 422)
        arquivo = self._relatorio("PENDENTES/export")
        self.assertIn("relatorio_fiscal.csv", arquivo.headers["content-disposition"])
        self.assertTrue(arquivo.content.decode("utf-8-sig").startswith("Proposta;Cliente;Obra/Site;Status fiscal;"))

    def test_zz_dump(self):
        if not os.environ.get("FASE0_DUMP"):
            self.skipTest("dump manual")
        self._build_scenario()
        out = {"exp": self._nums(self._shipping_list(limit=200)), "fiscal": self._nums(self._fiscal_list(limit=200))}
        out["by_status"] = {s: self._nums(self._fiscal_list(status=s, limit=200)) for s in ("FALTA_EMITIR_NOTA_FISCAL", "NOTA_FISCAL_PARCIAL", "NOTA_FISCAL_EMITIDA")}
        out["by_situation"] = {s: self._nums(self._fiscal_list(situation=s, limit=200)) for s in ("PENDENCIA_FISCAL_CRITICA", "DISPONIVEL_PARA_EMISSAO", "NF_PARCIAL", "CP_EM_PROCESSAMENTO", "NF_EMITIDA", "NF_RETIRADA_CLIENTE")}
        out["beta"] = self._nums(self._fiscal_list(search="beta", limit=200))
        out["indicators"] = self.client.get("/api/v1/fiscal/indicators", headers=self.headers).json()
        out["rows"] = {i: sorted(r["proposal_number"] for r in self.client.get(f"/api/v1/fiscal/indicator-rows/{i}", headers=self.headers).json()) for i in ("falta_emitir", "nf_parcial", "nf_emitida", "pendencia_critica", "mais_7_dias_sem_emissao", "peso_pendente", "peso_faturado")}
        print("\nDUMP" + json.dumps(out, default=str))

    # ---- parte 1: caracterizacao ---------------------------------------------
    def test_expedition_list_order_filter_and_pagination(self):
        self._build_scenario()
        full = self._shipping_list(limit=200)
        numbers = self._nums(full)
        self.assertEqual(numbers, EXPECTED_EXPEDITION_ORDER)
        self.assertEqual(full["total"], len(numbers))
        self.assertEqual(self._shipping_list(search="beta", limit=200)["total"], 2)
        self.assertEqual(self._nums(self._shipping_list(search="  BETA IND ")), ["EXP-B"])
        self.assertEqual(self._shipping_list(search="exp-c")["total"], 1)
        self.assertEqual(self._shipping_list(search="%")["total"], 0)
        page = self._shipping_list(limit=2, offset=1)
        self.assertEqual(page["total"], len(numbers))
        self.assertEqual(self._nums(page), numbers[1:3])
        self.assertEqual(page["limit"], 2)
        self.assertEqual(page["offset"], 1)
        self.assertEqual(self._shipping_list(limit=5, offset=50)["items"], [])
        for key in ("id", "shipping_status", "item_count", "available_quantity", "separated_quantity", "pending_quantity", "origins", "actions", "version"):
            self.assertIn(key, full["items"][0])

    def test_expedition_detail_still_available(self):
        ids = self._build_scenario()
        detail = self.client.get(f"/api/v1/shipping/proposals/{ids['B']}", headers=self.headers)
        self.assertEqual(detail.status_code, 200)
        self.assertEqual(len(detail.json()["items"]), 2)
        self.assertEqual(detail.json()["shipping_status"], "SEPARACAO_INICIADA")

    def test_lists_and_details_expose_the_invoice_numbers(self):
        # Coluna "NF" nas telas de Fiscal e Expedicao: a lista traz os numeros
        # das NFs registradas, sem uma consulta por linha.
        ids = self._build_scenario()
        fiscal = {row["proposal_number"]: row for row in self._fiscal_list(limit=200)["items"]}
        self.assertEqual(fiscal["EXP-C"]["invoice_numbers"], ["1001"])
        self.assertEqual(fiscal["EXP-B"]["invoice_numbers"], ["1002"])
        self.assertEqual(fiscal["EXP-A"]["invoice_numbers"], [])
        shipping = {row["proposal_number"]: row for row in self._shipping_list(limit=200)["items"]}
        self.assertEqual(shipping["EXP-C"]["invoice_numbers"], ["1001"])
        self.assertEqual(shipping["EXP-B"]["invoice_numbers"], ["1002"])
        self.assertEqual(shipping["EXP-A"]["invoice_numbers"], [])
        detail = self.client.get(f"/api/v1/shipping/proposals/{ids['B']}", headers=self.headers).json()
        self.assertEqual(detail["invoice_numbers"], ["1002"])
        fiscal_detail = self.client.get(f"/api/v1/fiscal/records/{fiscal['EXP-C']['id']}", headers=self.headers).json()
        self.assertEqual(fiscal_detail["invoice_numbers"], ["1001"])

    def test_search_finds_proposals_by_invoice_number_in_fiscal_and_expedition(self):
        # Busca pelo numero da NF (coluna "Nº da NF"): EXP-C tem a NF 1001 e
        # EXP-B a 1002; texto sem NF correspondente continua sem resultado.
        self._build_scenario()
        self.assertEqual(self._nums(self._fiscal_list(search="1001", limit=200)), ["EXP-C"])
        self.assertEqual(self._nums(self._fiscal_list(search="1002", limit=200)), ["EXP-B"])
        self.assertEqual(self._nums(self._shipping_list(search="1001", limit=200)), ["EXP-C"])
        self.assertEqual(self._nums(self._shipping_list(search=" 1002 ", limit=200)), ["EXP-B"])
        self.assertEqual(self._fiscal_list(search="1001", limit=200)["total"], 1)
        self.assertEqual(self._shipping_list(search="9999", limit=200)["items"], [])
        self.assertEqual(self._fiscal_list(search="9999", limit=200)["items"], [])
        # Busca por texto de proposta/cliente segue igual.
        self.assertEqual(self._nums(self._fiscal_list(search="beta", limit=200)), EXPECTED_FISCAL_SEARCH_BETA)
        # Substring: "100" casa 1001 e 1002.
        self.assertEqual(sorted(self._nums(self._fiscal_list(search="100", limit=200))), ["EXP-B", "EXP-C"])

    def test_expedition_items_list_has_one_row_per_item_with_the_proposal_context(self):
        # Aba "Itens em expedicao": uma linha por item que ainda tem saldo a
        # entregar, das propostas que estao na Expedicao.
        self._build_scenario()
        payload = self._shipping_items(limit=200)
        self.assertEqual(payload["total"], 5)
        # EM_SEPARACAO (A, E), SEPARACAO_INICIADA (B x2), SEPARADO (C); D foi
        # entregue por inteiro e F nem chegou na Expedicao.
        self.assertEqual(self._nums(payload), ["EXP-A", "EXP-E", "EXP-B", "EXP-B", "EXP-C"])
        self.assertEqual([row["item_number"] for row in payload["items"] if row["proposal_number"] == "EXP-B"], ["1", "2"])
        self.assertEqual([row["status"] for row in payload["items"]], ["EM_SEPARACAO", "EM_SEPARACAO", "SEPARACAO_INICIADA", "SEPARACAO_INICIADA", "SEPARADO"])
        first = payload["items"][0]
        for key in (
            "id", "proposal_id", "proposal_version", "proposal_number", "customer_name", "project_name", "lot", "item_number",
            "product_code", "description", "unit", "available_quantity", "separated_quantity", "delivered_quantity",
            "remanaged_quantity", "pending_quantity", "origin", "status", "version",
        ):
            self.assertIn(key, first)
        self.assertEqual((first["proposal_number"], first["customer_name"], first["unit"]), ("EXP-A", "Alfa Ltda", "un"))
        self.assertEqual((first["available_quantity"], first["pending_quantity"]), ("2.0000", "2.0000"))
        by_number = {(row["proposal_number"], row["item_number"]): row for row in payload["items"]}
        self.assertEqual(by_number[("EXP-B", "2")]["available_quantity"], "4.0000")

    def test_expedition_items_list_filters_search_status_and_paginates(self):
        self._build_scenario()
        self.assertEqual(self._nums(self._shipping_items(search="beta", limit=200)), ["EXP-E", "EXP-B", "EXP-B"])
        self.assertEqual(self._nums(self._shipping_items(search=" exp-c ")), ["EXP-C"])
        # Numero da NF (EXP-C tem a 1001) e texto do item (codigo/descricao).
        self.assertEqual(self._nums(self._shipping_items(search="1001")), ["EXP-C"])
        self.assertEqual(self._shipping_items(search="cod", limit=200)["total"], 5)
        self.assertEqual(self._shipping_items(search="linha 2", limit=200)["total"], 5)
        self.assertEqual(self._shipping_items(search="nada disso")["items"], [])
        self.assertEqual(self._shipping_items(search="%")["total"], 0)
        # Status do item.
        self.assertEqual(self._nums(self._shipping_items(status="SEPARADO")), ["EXP-C"])
        self.assertEqual(self._shipping_items(status="separacao_iniciada")["total"], 2)
        self.assertEqual(self._shipping_items(status="ENTREGUE")["items"], [])
        # Paginacao.
        page = self._shipping_items(limit=2, offset=1)
        self.assertEqual((page["total"], page["limit"], page["offset"]), (5, 2, 1))
        self.assertEqual(self._nums(page), ["EXP-E", "EXP-B"])
        self.assertEqual(self._shipping_items(limit=5, offset=50)["items"], [])

    def test_expedition_items_list_can_include_the_items_already_delivered(self):
        ids = self._build_scenario()
        detail = self.client.get(f"/api/v1/shipping/proposals/{ids['B']}", headers=self.headers).json()
        separated = self._post(f"/api/v1/shipping/proposals/{ids['B']}/separate-items", {"version": detail["version"]})
        first = sorted(separated["items"], key=lambda row: row["item_number"])[0]
        self._post(f"/api/v1/shipping/proposals/{ids['B']}/deliver-items", {"version": separated["version"], "items": [{"expedition_item_id": first["id"]}]})
        pending = self._shipping_items(limit=200)
        self.assertEqual(pending["total"], 4)
        self.assertNotIn(("EXP-B", "1"), [(row["proposal_number"], row["item_number"]) for row in pending["items"]])
        # Com pending_only=false volta o item entregue, mas so porque a proposta B
        # continua na Expedicao (o item 2 ainda tem saldo); D, entregue por
        # inteiro, segue de fora.
        everything = self._shipping_items(pending_only="false", limit=200)
        self.assertEqual(everything["total"], 5)
        delivered = [row for row in everything["items"] if row["status"] == "ENTREGUE"]
        self.assertEqual([(row["proposal_number"], row["item_number"]) for row in delivered], [("EXP-B", "1")])
        self.assertEqual(delivered[0]["pending_quantity"], "0.0000")
        self.assertEqual(delivered[0]["delivered_quantity"], "2.0000")
        self.assertNotIn("EXP-D", self._nums(everything))
        self.assertEqual(self._nums(self._shipping_items(pending_only="false", status="ENTREGUE")), ["EXP-B"])

    def _stage_ledger(self, proposal_id):
        response = self.client.get("/api/v1/shipping/remanagements/stage-ledger", params={"proposal_id": proposal_id}, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_stage_ledger_places_every_piece_in_a_stage_and_the_accounts_close(self):
        ids = self._build_scenario()
        expected = {
            # proposta -> (a fabricar, aguardando galv., na galv., pronta, entregue) do primeiro item
            "A": ("0.0000", "0.0000", "0.0000", "2.0000", "0.0000"),   # fabricada, na Expedicao
            "D": ("0.0000", "0.0000", "0.0000", "0.0000", "2.0000"),   # entregue
            "F": ("2.0000", "0.0000", "0.0000", "0.0000", "0.0000"),   # nem foi liberada: a fabricar
        }
        for key, stages in expected.items():
            with self.subTest(proposal=key):
                payload = self._stage_ledger(ids[key])
                self.assertEqual(payload["anomalies"], [])
                item = payload["items"][0]
                self.assertEqual((item["to_produce"], item["awaiting_galvanization"], item["in_galvanization"], item["ready"], item["delivered"]), stages)
                self.assertEqual(item["gap"], "0.0000")
                self.assertEqual(item["flow"], "SIMPLES")
        both = self._stage_ledger(ids["B"])
        self.assertEqual([row["requested"] for row in both["items"]], ["2.0000", "4.0000"])
        self.assertEqual([row["ready"] for row in both["items"]], ["2.0000", "4.0000"])
        for key in ids:
            self.assertEqual([a for a in self._stage_ledger(ids[key])["anomalies"] if a["severity"] == "ERROR"], [], key)

    def test_stage_ledger_follows_a_partial_delivery(self):
        ids = self._build_scenario()
        detail = self.client.get(f"/api/v1/shipping/proposals/{ids['B']}", headers=self.headers).json()
        separated = self._post(f"/api/v1/shipping/proposals/{ids['B']}/separate-items", {"version": detail["version"]})
        first = sorted(separated["items"], key=lambda row: row["item_number"])[0]
        self._post(f"/api/v1/shipping/proposals/{ids['B']}/deliver-items", {"version": separated["version"], "items": [{"expedition_item_id": first["id"], "quantity": "1.0000"}]})
        payload = self._stage_ledger(ids["B"])
        rows = {row["requested"]: row for row in payload["items"]}
        self.assertEqual((rows["2.0000"]["ready"], rows["2.0000"]["delivered"]), ("1.0000", "1.0000"))
        self.assertEqual(payload["anomalies"], [])

    def test_stage_ledger_requires_authentication_and_a_known_proposal(self):
        self.assertEqual(self.client.get("/api/v1/shipping/remanagements/stage-ledger", params={"proposal_id": 1}).status_code, 401)
        missing = self.client.get("/api/v1/shipping/remanagements/stage-ledger", params={"proposal_id": 999999}, headers=self.headers)
        self.assertEqual(missing.status_code, 404)

    def test_expedition_items_list_requires_the_expedition_view_permission(self):
        response = self.client.get("/api/v1/shipping/items")
        self.assertEqual(response.status_code, 401)

    def test_fiscal_list_filters_order_pagination_and_indicators(self):
        self._build_scenario()
        full = self._fiscal_list(limit=200)
        self.assertEqual(self._nums(full), EXPECTED_FISCAL_ORDER)
        self.assertEqual(full["total"], len(EXPECTED_FISCAL_ORDER))
        for status_value, expected in EXPECTED_FISCAL_BY_STATUS.items():
            self.assertEqual(self._nums(self._fiscal_list(status=status_value, limit=200)), expected, status_value)
        for situation, expected in EXPECTED_FISCAL_BY_SITUATION.items():
            self.assertEqual(self._nums(self._fiscal_list(situation=situation, limit=200)), expected, situation)
        self.assertEqual(self._nums(self._fiscal_list(search="beta", limit=200)), EXPECTED_FISCAL_SEARCH_BETA)
        page = self._fiscal_list(limit=2, offset=2)
        self.assertEqual(page["total"], len(EXPECTED_FISCAL_ORDER))
        self.assertEqual(self._nums(page), EXPECTED_FISCAL_ORDER[2:4])
        indicators = self.client.get("/api/v1/fiscal/indicators", headers=self.headers).json()
        self.assertEqual(indicators, EXPECTED_INDICATORS)
        for indicator, expected in EXPECTED_INDICATOR_ROWS.items():
            rows = self.client.get(f"/api/v1/fiscal/indicator-rows/{indicator}", headers=self.headers).json()
            self.assertEqual(sorted(r["proposal_number"] for r in rows), expected, indicator)

    def test_cancelled_proposal_leaves_both_lists(self):
        ids = self._build_scenario()
        current = self.client.get(f"/api/v1/proposals/{ids['A']}", headers=self.headers).json()
        self._post(f"/api/v1/proposals/{ids['A']}/cancel", {"version": current["version"], "reason": "teste"})
        self.assertNotIn("EXP-A", self._nums(self._shipping_list(limit=200)))
        self.assertNotIn("EXP-A", self._nums(self._fiscal_list(limit=200)))

    # ---- parte 2: GET sem escrita / derivados na escrita ---------------------
    def test_get_endpoints_do_not_write_derived_state(self):
        ids = self._build_scenario()
        record_id = self._fiscal_list(limit=1)["items"][0]["id"]
        statements: list[str] = []
        engine = get_engine().sync_engine

        def _capture(conn, cursor, statement, parameters, context, executemany):
            if statement.lstrip().split(None, 1)[0].upper() in {"INSERT", "UPDATE", "DELETE"}:
                statements.append(statement[:160].lower())

        event.listen(engine, "before_cursor_execute", _capture)
        try:
            self._shipping_list(limit=50)
            self.client.get(f"/api/v1/shipping/proposals/{ids['A']}", headers=self.headers)
            self._fiscal_list(limit=50)
            self.client.get(f"/api/v1/fiscal/records/{record_id}", headers=self.headers)
            self.client.get("/api/v1/fiscal/indicators", headers=self.headers)
            self.client.get("/api/v1/fiscal/indicator-rows/falta_emitir", headers=self.headers)
        finally:
            event.remove(engine, "before_cursor_execute", _capture)
        derived = [s for s in statements if any(t in s for t in ("expedition_items", "fiscal_records", "fiscal_items", "update proposals", "proposal_events"))]
        self.assertEqual(derived, [])

    def test_derived_rows_exist_right_after_write_without_any_read(self):
        self._build_scenario_no_reads()
        counts = asyncio.run(self._derived_counts())
        self.assertEqual(counts["fiscal_records"], 2)
        self.assertEqual(counts["fiscal_items_missing"], 0)
        self.assertEqual(counts["expedition_items"], 1)

    def _build_scenario_no_reads(self):
        # Somente escritas (POST): nenhuma leitura de Expedicao/Fiscal.
        self._ready("EXP-W1", [_item_payload("1", requires_galvanization=False)])
        self._create("EXP-W2", [_item_payload("1", requires_galvanization=False)])

    def test_backfill_is_idempotent_and_recreates_missing_rows(self):
        from api.app.modules.proposals import derived_sync

        self._build_scenario()
        before = asyncio.run(self._derived_counts())
        asyncio.run(derived_sync.backfill_derived_state())
        self.assertEqual(asyncio.run(self._derived_counts()), before)
        asyncio.run(self._wipe_derived())
        self.assertEqual(asyncio.run(self._derived_counts())["fiscal_records"], 0)
        asyncio.run(derived_sync.backfill_derived_state())
        asyncio.run(derived_sync.backfill_derived_state())
        after = asyncio.run(self._derived_counts())
        self.assertEqual(after["fiscal_records"], 6)
        self.assertEqual(after["fiscal_items_missing"], 0)
        self.assertEqual(self._nums(self._shipping_list(limit=200)), EXPECTED_EXPEDITION_ORDER_AFTER_WIPE)

    async def _derived_counts(self):
        async with get_sessionmaker()() as session:
            async def scalar(sql):
                return (await session.execute(text(sql))).scalar_one()

            return {
                "fiscal_records": await scalar("select count(*) from fiscal_records"),
                "fiscal_items": await scalar("select count(*) from fiscal_items"),
                "expedition_items": await scalar("select count(*) from expedition_items"),
                "fiscal_items_missing": await scalar("select count(*) from proposal_items pi join fiscal_records fr on fr.proposal_id=pi.proposal_id where pi.active and not exists (select 1 from fiscal_items fi where fi.fiscal_record_id=fr.id and fi.proposal_item_id=pi.id)"),
            }

    async def _wipe_derived(self):
        async with get_sessionmaker()() as session:
            for table in ("fiscal_events", "fiscal_invoice_items", "fiscal_invoices", "fiscal_items", "fiscal_records"):
                await session.execute(text(f"delete from {table}"))
            await session.commit()
