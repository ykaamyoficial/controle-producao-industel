"""Busca inteligente pelo numero da proposta (D3/D5/D6/D7) contra PostgreSQL real.

Entrada do Almoxarifado por chave canonica, AMBIGUA, sugestoes, SEM_PARAFUSOS fora da aba,
guarda de duplicata (criacao e sync), Almox+ por chave, lookup da Inspecao e numero de parcial.
"""

from __future__ import annotations

import asyncio
import unittest

from api.app.database.session import get_sessionmaker
from api.app.modules.almox_integration.repository import listar_estados
from api.app.modules.proposals.number_lookup import number_in_use
from api.tests._warehouse_support import WarehouseApiTestCase, _integration_enabled

API = "/api/v1"


@unittest.skipUnless(_integration_enabled(), "PostgreSQL integration tests require APP_ENV=test and POSTGRES_TEST_DATABASE_URL.")
class ProposalNumberLookupTests(WarehouseApiTestCase):
    def _enter(self, numbers):
        response = self.client.post(f"{API}/warehouse/proposals/enter", json={"numbers": numbers}, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()["items"]

    def _make_duplicate(self, official, twin):
        """Cria `official` e uma segunda proposta com a mesma chave (so o banco permite: a API agora recusa)."""
        first = self._make(official)
        second = self._make("TMP-" + twin.replace(" ", ""))
        self._set(second, proposal_number=twin, proposal_number_key=self._row(first).proposal_number_key)
        return first, second

    # ---- D3/D6: entrada por chave ---------------------------------------------------------------
    def test_variantes_do_numero_acham_a_mesma_proposta_e_entra_uma_vez(self):
        proposal_id = self._make("CP 05252")
        version_before = self._row(proposal_id).version
        first = self._enter(["CP 5252"])[0]
        self.assertEqual((first["result"], first["proposal_id"], first["number"], first["proposal_number"]), ("ENTROU", proposal_id, "CP 5252", "CP 05252"))
        for variant in ("cp05252", "CP5252", "5252", " cp-5252 "):
            with self.subTest(variant=variant):
                item = self._enter([variant])[0]
                self.assertEqual((item["result"], item["proposal_id"], item["proposal_number"]), ("JA_NA_ABA", proposal_id, "CP 05252"))
        self.assertEqual(self._warehouse_numbers(), {"CP 05252"})
        self.assertEqual(self._row(proposal_id).version, version_before + 1)  # so a primeira entrada mexeu na versao

    def test_numeros_de_mesma_chave_digitados_juntos_viram_um_resultado(self):
        self._make("CP 05252")
        items = self._enter(["CP 5252", "cp05252", "5252", "CP5252"])
        self.assertEqual([(item["number"], item["result"]) for item in items], [("CP 5252", "ENTROU")])

    def test_chave_com_duas_propostas_e_ambigua_e_nada_entra(self):
        first, second = self._make_duplicate("CP 05530", "CP05530")
        item = self._enter(["CP 5530"])[0]
        self.assertEqual((item["result"], item["proposal_id"], item["proposal_number"]), ("AMBIGUA", None, None))
        self.assertEqual(sorted(item["matches"]), ["CP 05530", "CP05530"])
        self.assertTrue(item["message"])
        self.assertIsNone(self._row(first).warehouse_status)
        self.assertIsNone(self._row(second).warehouse_status)
        self.assertEqual(self._warehouse_numbers(), set())

    def test_duplicata_antiga_com_uma_cancelada_entra_a_viva(self):
        first, second = self._make_duplicate("CP 05530", "CP05530")
        self._set(first, is_cancelled=True)
        item = self._enter(["CP 5530"])[0]
        self.assertEqual((item["result"], item["proposal_id"], item["proposal_number"]), ("ENTROU", second, "CP05530"))
        self.assertIsNone(self._row(first).warehouse_status)

    def test_duplicata_antiga_com_uma_inativa_entra_a_ativa(self):
        first, second = self._make_duplicate("CP 05531", "CP05531")
        self._set(second, active=False)
        item = self._enter(["5531"])[0]
        self.assertEqual((item["result"], item["proposal_id"]), ("ENTROU", first))

    def test_duplicata_antiga_duas_vivas_texto_identico_entra_a_identica(self):
        first, second = self._make_duplicate("CP 05530", "CP05530")
        for typed, expected in (("cp05530", second), (" CP 05530 ", first)):
            self._set(first, warehouse_status=None)
            self._set(second, warehouse_status=None)
            item = self._enter([typed])[0]
            self.assertEqual((item["result"], item["proposal_id"]), ("ENTROU", expected), typed)

    def test_duplicata_antiga_duas_vivas_sem_texto_identico_e_ambigua(self):
        self._make_duplicate("CP 05530", "CP05530")
        for typed in ("CP5530", "5530", "CP 5530"):
            item = self._enter([typed])[0]
            self.assertEqual(item["result"], "AMBIGUA", typed)
        self.assertEqual(self._warehouse_numbers(), set())

    def test_duas_canceladas_continua_ambigua(self):
        first, second = self._make_duplicate("CP 05530", "CP05530")
        self._set(first, is_cancelled=True)
        self._set(second, is_cancelled=True)
        self.assertEqual(self._enter(["CP 5530"])[0]["result"], "AMBIGUA")

    def test_nao_encontrada_sugere_numeros_oficiais_parecidos(self):
        self._make("CP 05252")
        self._make("CP 05253")
        self._make("CP 07777")
        item = self._enter(["CP 5254"])[0]
        self.assertEqual(item["result"], "NAO_ENCONTRADA")
        self.assertEqual(item["suggestions"], ["CP 05253", "CP 05252"])  # mais proximo numericamente primeiro
        far = self._enter(["CP 9999"])[0]
        self.assertEqual((far["result"], far["suggestions"]), ("NAO_ENCONTRADA", []))
        found = self._enter(["CP 5252"])[0]
        self.assertEqual(found["suggestions"], [])

    def test_sugestao_vai_ate_5_e_so_de_proposta_mae_ativa(self):
        for number in range(5251, 5258):
            self._make(f"CP {number:05d}")
        item = self._enter(["CP 5258"])[0]
        self.assertEqual(item["suggestions"], ["CP 05257", "CP 05256", "CP 05255", "CP 05254", "CP 05253"])
        mae = self._make("CP 07770")
        self._make("CP 07771", parent_proposal_id=mae)
        self._make("CP 07772", active=False)
        self._make("CP 07773", is_cancelled=True)
        self.assertEqual(self._enter(["CP 7774"])[0]["suggestions"], ["CP 07770"])  # 07771 e filha, 07772 inativa, 07773 cancelada
        self.assertEqual(self._suggest("CP 7774"), ["CP 07770"])

    def _suggest(self, q):
        response = self.client.get(f"{API}/proposals/number-suggestions", params={"q": q}, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        return [row["proposal_number"] for row in response.json()]

    # ---- D7: SEM_PARAFUSOS fora da aba ---------------------------------------------------------
    def test_sem_parafusos_sai_de_lista_itens_e_contador_e_a_entrada_diz_sem_almoxarifado(self):
        sem = self._make("CP 06000", items=2, warehouse_status="SEM_PARAFUSOS")
        self._make("CP 06001", warehouse_status="SEPARADO")
        listed = self._warehouse_list()
        self.assertEqual({row["proposal_number"] for row in listed["items"]}, {"CP 06001"})
        self.assertEqual((listed["total"], listed["pending_stock_deduction"]), (1, 1))
        items = self.client.get(f"{API}/warehouse/items", params={"limit": 200}, headers=self.headers).json()
        self.assertEqual({row["proposal_number"] for row in items["items"]}, {"CP 06001"})
        self.assertEqual(items["total"], 1)
        self.assertEqual(self._warehouse_list(status="SEM_PARAFUSOS")["items"], [])
        item = self._enter(["CP6000"])[0]
        self.assertEqual((item["result"], item["proposal_id"], item["proposal_number"]), ("SEM_ALMOXARIFADO", sem, "CP 06000"))
        self.assertEqual(item["message"], "Marcada como sem almoxarifado.")
        self.assertEqual(self._row(sem).warehouse_status, "SEM_PARAFUSOS")  # nao reabre
        self.assertEqual(self._row(sem).version, 1)
        # o dado continua nas demais telas
        self.assertEqual(self.client.get(f"{API}/proposals/{sem}", headers=self.headers).json()["warehouse_status"], "SEM_PARAFUSOS")

    # ---- D5: guarda de duplicata -----------------------------------------------------------------
    def _create(self, number):
        from api.tests.test_proposals_integration import _item_payload, _proposal_payload

        return self.client.post(f"{API}/proposals", json=_proposal_payload(number, [_item_payload("1")]), headers=self.headers)

    def test_criacao_com_chave_existente_da_409_proposal_number_duplicate(self):
        self._make("CP 05252")
        for variant in ("CP05252", "cp 5252", "5252", "CP-5252"):
            with self.subTest(variant=variant):
                response = self._create(variant)
                self.assertEqual((response.status_code, response.json()["error"]["code"]), (409, "PROPOSAL_NUMBER_DUPLICATE"))
                self.assertIn("CP 05252", response.json()["error"]["message"])
        same = self._create("CP 05252")
        self.assertEqual((same.status_code, same.json()["error"]["code"]), (409, "PROPOSAL_NUMBER_ALREADY_EXISTS"))
        self.assertEqual(self._create("CP 05253").status_code, 201)
        # parcial `-1` tem chave propria: nao colide com a mae
        self.assertEqual(self._create("CP 05252-1").status_code, 201)

    def test_cancelada_e_inativa_nao_ocupam_a_chave(self):
        self._make("CP 05252", is_cancelled=True)
        self.assertEqual(self._create("CP05252").status_code, 201)
        self._make("CP 05260", active=False)
        self.assertEqual(self._create("CP05260").status_code, 201)
        self.assertEqual(self._create("cp 5252").json()["error"]["code"], "PROPOSAL_NUMBER_DUPLICATE")  # a nova, viva, ocupa

    def _sync(self, legacy_id, number, seed):
        proposal = {
            "legacy_id": legacy_id, "proposal_number": number, "customer_name": "Cliente Legado", "current_area": "PRODUCAO", "current_status": "EM PRODUCAO",
            "source": "sqlite", "source_hash": f"{seed:064d}",
            "items": [{"legacy_id": legacy_id * 10 + 1, "item_number": "99", "description": "Item", "quantity": "1.0000", "unit_weight": "1.0000", "total_weight": "1.0000", "produce_internally": "sim", "requires_galvanization": "nao", "source_hash": f"{legacy_id:064d}"}],
        }
        batch = {"source_identifier": "legacy.db", "dry_run": False, "batch_number": 1, "batch_total": 1, "proposals": [proposal]}
        response = self.client.post(f"{API}/admin/sync/proposals", json=batch, headers=self.headers)
        self.assertEqual(response.status_code, 200, response.text)
        return response.json()

    def test_sync_rejeita_proposta_nova_e_renomeio_para_chave_ocupada(self):
        self.assertEqual(self._sync(800, "CP 05252", 1)["created"], 1)
        nova = self._sync(801, "CP05252", 2)
        self.assertEqual((nova["created"], nova["rejected"]), (0, 1))
        self.assertIn("CP 05252", nova["errors"][0])
        self.assertEqual(self._sync(802, "CP 05300", 3)["created"], 1)
        renomeio = self._sync(802, "cp5252", 4)  # mesma legacy_id, hash novo, numero cai na chave da outra
        self.assertEqual((renomeio["updated"], renomeio["rejected"]), (0, 1))
        self.assertEqual(sorted(self._numbers()), ["CP 05252", "CP 05300"])
        livre = self._sync(802, "CP 05301", 5)  # renomeio para chave livre segue
        self.assertEqual((livre["updated"], livre["rejected"]), (1, 0))

    def test_sync_dry_run_aplica_o_mesmo_guarda_da_rodada_real(self):
        self.assertEqual(self._sync(800, "CP 05252", 1)["created"], 1)
        self.assertEqual(self._sync(802, "CP 05300", 3)["created"], 1)

        def dry(*payloads):
            proposals = [
                {
                    "legacy_id": legacy_id, "proposal_number": number, "customer_name": "Cliente Legado", "current_area": "PRODUCAO", "current_status": "EM PRODUCAO",
                    "source": "sqlite", "source_hash": f"{seed:064d}", "items": [],
                }
                for legacy_id, number, seed in payloads
            ]
            batch = {"source_identifier": "legacy.db", "dry_run": True, "batch_number": 1, "batch_total": 1, "proposals": proposals}
            response = self.client.post(f"{API}/admin/sync/proposals", json=batch, headers=self.headers)
            self.assertEqual(response.status_code, 200, response.text)
            return response.json()

        nova = dry((801, "CP05252", 2))
        self.assertEqual((nova["created"], nova["rejected"]), (0, 1))
        renomeio = dry((802, "cp5252", 4))
        self.assertEqual((renomeio["updated"], renomeio["rejected"]), (0, 1))
        no_lote = dry((810, "CP 05400", 5), (811, "CP05400", 6), (812, "CP 05401", 7))
        self.assertEqual((no_lote["created"], no_lote["rejected"]), (2, 1))
        self.assertEqual(sorted(self._numbers()), ["CP 05252", "CP 05300"])  # dry run nao grava

    def test_sync_reenvio_de_duplicata_antiga_ja_existente_nao_quebra(self):
        first, second = self._make_duplicate("CP 05530", "CP05530")
        self._set(first, legacy_id=810)
        self._set(second, legacy_id=811)
        for legacy_id, number, seed in ((810, "CP 05530", 1), (811, "CP05530", 2)):
            result = self._sync(legacy_id, number, seed)
            self.assertEqual((result["updated"], result["rejected"], result["errors"]), (1, 0, []), number)

    def _numbers(self):
        listed = self.client.get(f"{API}/proposals", params={"limit": 200}, headers=self.headers).json()
        return [row["proposal_number"] for row in listed["items"]]

    # ---- parcial -----------------------------------------------------------------------------------
    def test_numero_de_parcial_considera_a_chave(self):
        self._make("CP 05252")
        self._make("CP05252-1")

        async def go():
            async with get_sessionmaker()() as session:
                return [await number_in_use(session, number) for number in ("CP 5252-1", "CP 05252-2", "CP 05252")]

        self.assertEqual(asyncio.run(go()), [True, False, True])

    # ---- Almox+ --------------------------------------------------------------------------------------
    def _estados(self, numeros):
        async def go():
            async with get_sessionmaker()() as session:
                return await listar_estados(session, estado=None, numeros=numeros)

        return asyncio.run(go())

    def test_almox_um_item_por_numero_pedido_e_duplicata_nao_e_escolhida_a_esmo(self):
        self._make("CP 05252")
        self._make("CP 05253", is_cancelled=True)
        items = self._estados(["CP5252", "cp 05252", "5253", "CP 9999", "  "])
        self.assertEqual(
            [(i["numero_proposta_nomus"], i["numero_oficial"], i["estado"]) for i in items],
            [("CP5252", "CP 05252", "NAO_LIBERADA"), ("cp 05252", "CP 05252", "NAO_LIBERADA"), ("5253", "CP 05253", "RETIRADA"), ("CP 9999", None, "DESCONHECIDA")],
        )
        self.assertNotIn("numero_consultado", items[0])
        self._make_duplicate("CP 05530", "CP05530")
        both = self._estados(["CP 5530", "CP05530", " cp05530 "])  # o 3o repete o 2o (sem caixa/espacos): um item so
        self.assertEqual(
            [(i["numero_proposta_nomus"], i["numero_oficial"], i["estado"]) for i in both],
            [("CP 5530", None, "DESCONHECIDA"), ("CP05530", "CP05530", "NAO_LIBERADA")],  # cada pedido resolve pelo seu texto
        )
        first, second = self._make_duplicate("CP 05540", "CP05540")
        self._set(first, is_cancelled=True)
        viva = self._estados(["5540"])  # cancelada + viva: vale a viva
        self.assertEqual((viva[0]["numero_oficial"], viva[0]["estado"]), ("CP05540", "NAO_LIBERADA"))

    # ---- Inspecao ------------------------------------------------------------------------------------
    def test_inspecao_lookup_por_chave_e_duplicata_da_409(self):
        self._make("CP 05610")
        for variant in ("cp05610", "CP-5610", "5610"):
            response = self.client.get(f"{API}/inspections/proposal-lookup", params={"number": variant}, headers=self.headers)
            self.assertEqual((response.status_code, response.json()["proposal_number"]), (200, "CP 05610"), variant)
        self._make_duplicate("CP 05530", "CP05530")
        response = self.client.get(f"{API}/inspections/proposal-lookup", params={"number": "CP 5530"}, headers=self.headers)
        self.assertEqual((response.status_code, response.json()["error"]["code"]), (409, "INSPECTION_PROPOSAL_AMBIGUOUS"))
        self.assertIn("CP05530", response.json()["error"]["message"])
        exact = self.client.get(f"{API}/inspections/proposal-lookup", params={"number": " cp05530 "}, headers=self.headers)
        self.assertEqual((exact.status_code, exact.json()["proposal_number"]), (200, "CP05530"))

    def test_inspecao_lookup_duplicata_com_cancelada_acha_a_viva(self):
        first, second = self._make_duplicate("CP 05530", "CP05530")
        self._set(first, is_cancelled=True)
        response = self.client.get(f"{API}/inspections/proposal-lookup", params={"number": "5530"}, headers=self.headers)
        self.assertEqual((response.status_code, response.json()["proposal_number"], response.json()["is_cancelled"]), (200, "CP05530", False))


if __name__ == "__main__":
    unittest.main()
