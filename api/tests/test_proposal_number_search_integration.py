"""Busca livre e tolerante pelo numero da proposta (D3) contra PostgreSQL real.

Variantes do numero (`CP5252`, `5252`, `cp 5252`) acham `CP 05252` nas listas que usam
`_proposal_search_clause`/`number_search_clause`; texto de cliente segue como antes; e
`GET /proposals/number-suggestions` ("Voce quis dizer...?").
"""

from __future__ import annotations

import asyncio
import unittest
from datetime import date

from sqlalchemy import text

from api.app.database.session import get_engine, get_sessionmaker
from api.app.modules.inspection.models import Inspection
from api.app.modules.logistics.models import LogisticsLog, LogisticsLogItem
from api.app.modules.proposals.number_lookup import number_search_clause, number_search_matches
from api.tests._warehouse_support import WarehouseApiTestCase, _integration_enabled

API = "/api/v1"
VARIANTS = ("CP5252", "5252", "cp 5252", "CP 05252", "cp-05252", "  05252 ")


class NumberSearchPureTests(unittest.TestCase):
    def test_clause_so_para_entrada_que_parece_numero(self):
        for typed in ("CP5252", "5252", "cp 5252", "CP 05252-1"):
            self.assertNotEqual(str(number_search_clause(typed)), "false", typed)
        for typed in (None, "", "  ", "acme", "lote 3 b", "CP 5252 obra"):
            self.assertEqual(str(number_search_clause(typed)), "false", typed)

    def test_gemeo_python(self):
        self.assertTrue(number_search_matches("cp5252", "CP 05252"))
        self.assertTrue(number_search_matches("5252", "CP 05252-1"))
        self.assertFalse(number_search_matches("5252", "CP 52520"))
        self.assertFalse(number_search_matches("CP5252", "CP 52520"))
        self.assertFalse(number_search_matches("cliente", "CP 05252"))

    def test_sufixo_de_parcial_com_p_e_hifen_com_espacos(self):
        for typed in ("CP5252-P1", "CP5252-p1", "CP 5252 - 1", "CP 5252 -1", "CP5252- 1"):
            self.assertNotEqual(str(number_search_clause(typed)), "false", typed)
        self.assertTrue(number_search_matches("CP 5252 - 1", "CP 05252-1"))
        self.assertTrue(number_search_matches("cp5252-p1", "CP 05252-P1"))
        self.assertFalse(number_search_matches("CP 5252 - 2", "CP 05252-1"))
        self.assertEqual(str(number_search_clause("CP 5252 - 1 obra")), "false")


@unittest.skipUnless(_integration_enabled(), "PostgreSQL integration tests require APP_ENV=test and POSTGRES_TEST_DATABASE_URL.")
class ProposalNumberSearchTests(WarehouseApiTestCase):
    def setUp(self):
        super().setUp()

        async def clean():
            async with get_engine().begin() as conn:
                await conn.execute(text("TRUNCATE TABLE logistics_logs, logistics_loads, inspections RESTART IDENTITY CASCADE"))

        asyncio.run(clean())

    def _numbers(self, path, search, **params):
        if search is not None:
            params["search"] = search
        response = self.client.get(f"{API}{path}", params={"limit": 200, **params}, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        return sorted({row["proposal_number"] for row in response.json()["items"]})

    def _suggest(self, q):
        response = self.client.get(f"{API}/proposals/number-suggestions", params={"q": q}, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    # ---- listas que passam por _proposal_search_clause -------------------------------------------
    def test_variantes_acham_a_proposta_nas_listas(self):
        self._make("CP 05252", warehouse_status="EM_SEPARACAO")
        self._make("CP 07777", warehouse_status="EM_SEPARACAO")
        exercised = []
        for path in ("/proposals", "/warehouse/proposals", "/warehouse/items", "/production/proposals", "/production/items",
                     "/shipping/proposals", "/shipping/items", "/fiscal/records"):
            visible = self._numbers(path, None)
            if "CP 05252" not in visible:
                continue  # a lista nao mostra proposta recem criada (area/status); coberta pelas que mostram
            exercised.append(path)
            for variant in VARIANTS:
                with self.subTest(path=path, variant=variant):
                    self.assertEqual(self._numbers(path, variant), ["CP 05252"])
            with self.subTest(path=path, typed="cliente"):
                self.assertEqual(self._numbers(path, "cliente"), visible)
        self.assertTrue({"/proposals", "/warehouse/proposals", "/warehouse/items"} <= set(exercised), exercised)

    def test_filtro_proposal_number_da_listagem_geral(self):
        self._make("CP 05252")
        self._make("CP 07777")
        for variant in VARIANTS:
            with self.subTest(variant=variant):
                self.assertEqual(self._numbers("/proposals", None, proposal_number=variant), ["CP 05252"])

    def test_texto_de_cliente_e_projeto_continua_como_antes(self):
        self._make("CP 05252")
        self.assertEqual(self._numbers("/proposals", "clien"), ["CP 05252"])
        self.assertEqual(self._numbers("/proposals", "site"), ["CP 05252"])
        self.assertEqual(self._numbers("/proposals", "cliente 5252"), [])  # texto+numero: so substring, nao vira chave
        self.assertEqual(self._numbers("/proposals", "naoexiste"), [])

    def test_substring_parcial_e_limites_da_chave(self):
        for number in ("CP 05252", "CP 05252-1", "CP 52520", "CP 15252"):
            self._make(number)
        # entrada completa de numero: chave igual ou parcial dela; CP52520 so entra pelo substring puro de digitos
        self.assertEqual(self._numbers("/proposals", "CP5252"), ["CP 05252", "CP 05252-1"])
        # `cp 5252` e substring literal de `cp 52520` no texto original (busca enquanto digita, como sempre foi)
        self.assertEqual(self._numbers("/proposals", "cp 5252"), ["CP 05252", "CP 05252-1", "CP 52520"])
        self.assertEqual(self._numbers("/proposals", "5252"), ["CP 05252", "CP 05252-1", "CP 15252", "CP 52520"])  # substring de digitos, como sempre foi
        self.assertEqual(self._numbers("/proposals", "CP5252-1"), ["CP 05252-1"])

    def test_duas_duplicatas_antigas_aparecem_juntas(self):
        first = self._make("CP 05530")
        second = self._make("TMP-CP05530")
        self._set(second, proposal_number="CP05530", proposal_number_key=self._row(first).proposal_number_key)
        self.assertEqual(self._numbers("/proposals", "CP 5530"), ["CP 05530", "CP05530"])
        self.assertEqual(self._numbers("/proposals", "5530"), ["CP 05530", "CP05530"])

    def test_numero_sem_prefixo_cp_continua_achavel(self):
        self._make("AB 0123")
        self.assertEqual(self._numbers("/proposals", "ab123"), ["AB 0123"])
        self.assertEqual(self._numbers("/proposals", "0123"), ["AB 0123"])

    # ---- Inspecao e Logistica --------------------------------------------------------------------
    def _seed_inspections(self):
        first = self._make("CP 05252", order_reference="PD-1")
        second = self._make("CP 07777", order_reference="PD-2")

        async def go():
            async with get_sessionmaker()() as session:
                session.add_all([Inspection(pd_code="PD-1", stage="pendente"), Inspection(pd_code="PD-2", stage="pendente")])
                await session.commit()

        asyncio.run(go())
        return first, second

    def test_inspecao_busca_pelo_numero_variante(self):
        self._seed_inspections()
        for variant in VARIANTS:
            with self.subTest(variant=variant):
                response = self.client.get(f"{API}/inspections", params={"search": variant}, headers=self.headers)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual([row["pd_code"] for row in response.json()["items"]], ["PD-1"])
        self.assertEqual(self.client.get(f"{API}/inspections", params={"search": "PD-2"}, headers=self.headers).json()["total"], 1)

    def test_logistica_logs_pelo_numero_variante(self):
        first, second = self._seed_inspections()

        async def go():
            async with get_sessionmaker()() as session:
                for code, proposal_id in (("LOG101", first), ("LOG102", second)):
                    log = LogisticsLog(code=code, state="EQT-MA", requested_date=date(2026, 7, 1), reserved_date=date(2026, 7, 1), loading_date=date(2026, 7, 2), delivery_date=date(2026, 7, 3), stage="reservada")
                    session.add(log)
                    await session.flush()
                    session.add(LogisticsLogItem(log_id=log.id, proposal_id=proposal_id, status="ok"))
                await session.commit()

        asyncio.run(go())
        for variant in VARIANTS:
            with self.subTest(variant=variant):
                response = self.client.get(f"{API}/logistics/logs", params={"search": variant}, headers=self.headers)
                self.assertEqual(response.status_code, 200, response.text)
                self.assertEqual([row["code"] for row in response.json()["items"]], ["LOG101"])

    def test_logistica_elegiveis_pelo_numero_variante(self):
        self._seed_inspections()
        for variant in VARIANTS:
            with self.subTest(variant=variant):
                self.assertEqual(self._numbers("/logistics/eligible-proposals", variant), ["CP 05252"])

    # ---- sugestao "Voce quis dizer...?" ----------------------------------------------------------
    def test_sugestao_para_erro_de_um_digito(self):
        for number in ("CP 05252", "CP 05253", "CP 07777"):
            self._make(number)
        self.assertEqual(self._suggest("CP 5254"), [{"proposal_number": "CP 05253", "key": "CP5253"}, {"proposal_number": "CP 05252", "key": "CP5252"}])
        self.assertEqual(self._suggest("5242"), [{"proposal_number": "CP 05252", "key": "CP5252"}])  # um digito diferente
        self.assertEqual(self._suggest("525"), [{"proposal_number": "CP 05252", "key": "CP5252"}, {"proposal_number": "CP 05253", "key": "CP5253"}])  # digito faltando

    def test_sugestao_vazia_quando_acha_exato_ou_consulta_curta_ou_longe(self):
        self._make("CP 05252")
        self._make("CP 05253")
        self.assertEqual(self._suggest("cp 5252"), [])  # numero existe: sem sugestao
        self.assertEqual(self._suggest("52"), [])  # menos de 3 digitos
        self.assertEqual(self._suggest("9999"), [])
        self.assertEqual(self._suggest("cliente"), [])

    def test_sugestao_so_de_mae_ativa_limite_5_e_permissao(self):
        for number in range(5251, 5258):
            self._make(f"CP {number:05d}")
        mae = self._make("CP 07770")
        self._make("CP 07771", parent_proposal_id=mae)
        inativa = self._make("CP 05258")
        self._set(inativa, active=False)
        self.assertEqual([row["proposal_number"] for row in self._suggest("CP 5259")], ["CP 05257", "CP 05256", "CP 05255", "CP 05254", "CP 05253"])
        self.assertEqual(self._suggest("7772"), [{"proposal_number": "CP 07770", "key": "CP7770"}])
        self.assertEqual(self.client.get(f"{API}/proposals/number-suggestions", params={"q": "5259"}).status_code, 401)
        sem_permissao = self._seed_user("semperm", [])
        self.assertEqual(self.client.get(f"{API}/proposals/number-suggestions", params={"q": "5259"}, headers=sem_permissao).status_code, 403)
        leitor = self._seed_user("leitor", ["proposals.view"])
        self.assertEqual(self.client.get(f"{API}/proposals/number-suggestions", params={"q": "5259"}, headers=leitor).status_code, 200)
        for permission in ("inspection.view", "logistics.view"):
            usuario = self._seed_user(permission.replace(".", "_"), [permission])
            self.assertEqual(self.client.get(f"{API}/proposals/number-suggestions", params={"q": "5259"}, headers=usuario).status_code, 200, permission)
        self.assertEqual(self.client.get(f"{API}/proposals/number-suggestions", headers=self.headers).status_code, 422)


if __name__ == "__main__":
    unittest.main()
