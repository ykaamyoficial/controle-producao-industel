"""Desktop e web gravando na mesma proposta: a escrita trava a linha antes de conferir a versao.
Lista de itens vazia nunca significa "todos"."""

from __future__ import annotations

import asyncio
import threading
import unittest
from unittest import mock

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

from api.app.database.session import get_sessionmaker
from api.app.modules.auth.models import User
from api.app.modules.proposals import service, undo
from api.app.modules.proposals.models import ExpeditionItem, Proposal, ProposalItem
from api.app.modules.proposals.schemas import ExpeditionItemsRequest, GalvanizationReturnRequest, ProposalUndoRequest
from api.tests._warehouse_support import WarehouseApiTestCase, _integration_enabled, _item_payload
from api.tests.test_proposals_integration import TEST_DATABASE_URL, _proposal_payload

API = "/api/v1"


@unittest.skipUnless(_integration_enabled(), "PostgreSQL integration tests require APP_ENV=test and POSTGRES_TEST_DATABASE_URL.")
class ProposalWriteLockTests(WarehouseApiTestCase):
    # ---- cenario ------------------------------------------------------------
    def _post(self, url, body):
        response = self.client.post(f"{API}{url}", json=body, headers=self.headers)
        self.assertLess(response.status_code, 300, response.text)
        return response.json()

    def _version(self, proposal_id):
        return self._row(proposal_id).version

    def _in_production(self, number) -> int:
        """Proposta liberada e com a producao iniciada; item sem galvanizacao (vai direto para a Expedicao)."""
        created = self._post("/proposals", _proposal_payload(number, [_item_payload("1", requires_galvanization=False)]))
        proposal_id = int(created["id"])
        self._post(f"/proposals/{proposal_id}/status", {"version": 1, "to_area": "PRODUCAO", "to_status": "LIBERADO_PRODUCAO", "reason": "Liberacao"})
        self._post(f"/production/proposals/{proposal_id}/start", {"version": self._version(proposal_id)})
        return proposal_id

    def _in_expedition(self, number, *, separate=False) -> int:
        proposal_id = self._in_production(number)
        self._post(f"/production/proposals/{proposal_id}/complete-items", {"version": self._version(proposal_id)})
        self._post(f"/shipping/proposals/{proposal_id}/start-separation", {"version": self._version(proposal_id)})
        if separate:
            self._post(f"/shipping/proposals/{proposal_id}/separate-items", {"version": self._version(proposal_id)})
        return proposal_id

    def _quantities(self, proposal_id):
        async def go():
            async with get_sessionmaker()() as session:
                produced = (await session.execute(select(ProposalItem.produced).where(ProposalItem.proposal_id == proposal_id))).scalars().all()
                shipped = (await session.execute(select(ExpeditionItem.separated_quantity, ExpeditionItem.delivered_quantity).where(ExpeditionItem.proposal_id == proposal_id))).all()
                return produced, [tuple(row) for row in shipped]

        return asyncio.run(go())

    def _assert_waits_for_lock(self, proposal_id, method, url, body):
        """Outra conexao segura a linha, o pedido tem de esperar e, solta a trava com versao nova, receber 409."""
        loop = asyncio.new_event_loop()  # a conexao do asyncpg nao pode trocar de laco
        engine = create_async_engine(TEST_DATABASE_URL, poolclass=NullPool)
        connection = loop.run_until_complete(engine.connect())
        result = {}
        thread = threading.Thread(target=lambda: result.update(response=self.client.request(method, f"{API}{url}", json=body, headers=self.headers)))
        try:
            loop.run_until_complete(connection.execute(text("SELECT id FROM proposals WHERE id = :id FOR NO KEY UPDATE"), {"id": proposal_id}))
            thread.start()
            thread.join(0.7)
            self.assertTrue(thread.is_alive(), result.get("response") and result["response"].text)
            loop.run_until_complete(connection.execute(text("UPDATE proposals SET version = version + 1 WHERE id = :id"), {"id": proposal_id}))
            loop.run_until_complete(connection.commit())
        finally:
            loop.run_until_complete(connection.close())
            loop.run_until_complete(engine.dispose())
            loop.close()
            if thread.ident is not None:
                thread.join(15)
        response = result["response"]
        self.assertEqual((response.status_code, response.json().get("error", {}).get("code")), (409, "PROPOSAL_VERSION_CONFLICT"), response.text)

    # ---- trava ---------------------------------------------------------------
    def test_status_do_almoxarifado_espera_a_trava_e_recusa_versao_velha(self):
        proposal_id = self._make("T-ALM", warehouse_status="EM_SEPARACAO")
        self._assert_waits_for_lock(proposal_id, "POST", f"/warehouse/proposals/{proposal_id}/status", {"version": self._version(proposal_id), "status": "SEPARADO"})
        self.assertEqual(self._row(proposal_id).warehouse_status, "EM_SEPARACAO")

    def test_cancelamento_espera_a_trava(self):
        proposal_id = self._make("T-CAN")
        self._assert_waits_for_lock(proposal_id, "POST", f"/proposals/{proposal_id}/cancel", {"version": self._version(proposal_id), "reason": "Teste"})
        self.assertFalse(self._row(proposal_id).is_cancelled)

    def test_liberacao_espera_a_trava(self):
        proposal_id = self._make("T-LIB")
        body = {"version": self._version(proposal_id), "to_area": "PRODUCAO", "to_status": "LIBERADO_PRODUCAO", "reason": "Liberacao"}
        self._assert_waits_for_lock(proposal_id, "POST", f"/proposals/{proposal_id}/status", body)
        self.assertEqual(self._row(proposal_id).current_area, "CONTROLE_GERAL")

    def test_fluxo_espera_a_trava(self):
        proposal_id = self._in_production("T-FLX")
        item = self.client.get(f"{API}/production/proposals/{proposal_id}", headers=self.headers).json()["items"][0]
        body = {"version": self._version(proposal_id), "items": [{"item_id": item["id"], "requires_galvanization": True}]}
        self._assert_waits_for_lock(proposal_id, "PATCH", f"/production/proposals/{proposal_id}/item-flow", body)

    def test_pesos_esperam_a_trava(self):
        proposal_id = self._in_production("T-PES")
        item = self.client.get(f"{API}/production/proposals/{proposal_id}", headers=self.headers).json()["items"][0]
        body = {"version": self._version(proposal_id), "items": [{"item_id": item["id"], "unit_weight": "9.0000"}]}
        self._assert_waits_for_lock(proposal_id, "PATCH", f"/production/proposals/{proposal_id}/item-weights", body)

    def test_inicio_da_separacao_espera_a_trava(self):
        proposal_id = self._in_production("T-INI")
        self._post(f"/production/proposals/{proposal_id}/complete-items", {"version": self._version(proposal_id)})
        self._assert_waits_for_lock(proposal_id, "POST", f"/shipping/proposals/{proposal_id}/start-separation", {"version": self._version(proposal_id)})

    def test_separacao_espera_a_trava(self):
        proposal_id = self._in_expedition("T-SEP")
        before = self._quantities(proposal_id)
        self._assert_waits_for_lock(proposal_id, "POST", f"/shipping/proposals/{proposal_id}/separate-items", {"version": self._version(proposal_id)})
        self.assertEqual(self._quantities(proposal_id), before)

    def test_entrega_espera_a_trava(self):
        proposal_id = self._in_expedition("T-ENT", separate=True)
        before = self._quantities(proposal_id)
        self._assert_waits_for_lock(proposal_id, "POST", f"/shipping/proposals/{proposal_id}/deliver-items", {"version": self._version(proposal_id)})
        self.assertEqual(self._quantities(proposal_id), before)

    # ---- lista vazia ----------------------------------------------------------
    def test_lista_vazia_de_itens_e_recusada(self):
        for url, field, proposal_id in (
            ("/production/proposals/{}/complete-items", "item_ids", self._in_production("V-PRD")),
            ("/shipping/proposals/{}/separate-items", "items", self._in_expedition("V-SEP")),
            ("/shipping/proposals/{}/deliver-items", "items", self._in_expedition("V-ENT", separate=True)),
        ):
            with self.subTest(url=url):
                before = (self._quantities(proposal_id), self._version(proposal_id))
                response = self.client.post(f"{API}{url.format(proposal_id)}", json={"version": before[1], field: []}, headers=self.headers)
                self.assertEqual(response.status_code, 422, response.text)
                self.assertEqual((self._quantities(proposal_id), self._version(proposal_id)), before)


@unittest.skipUnless(_integration_enabled(), "PostgreSQL integration tests require APP_ENV=test and POSTGRES_TEST_DATABASE_URL.")
class ProposalFamilyLockTests(WarehouseApiTestCase):
    """Filha que converge grava a mae e as irmas: quem escreve numa filha trava a mae antes."""

    _post = ProposalWriteLockTests._post
    _version = ProposalWriteLockTests._version

    def _children(self, parent_id):
        async def go():
            async with get_sessionmaker()() as session:
                rows = (await session.execute(select(Proposal.id).where(Proposal.parent_proposal_id == parent_id, Proposal.active.is_(True)).order_by(Proposal.id))).scalars().all()
                return list(rows)

        return asyncio.run(go())

    def _family(self, number, *, galvanized=False):
        """Mae com 2 itens produzidos em duas levas: duas filhas. Sem galvanizacao as duas ficam em SEPARACAO_INICIADA."""
        items = [_item_payload(n, requires_galvanization=galvanized) for n in ("1", "2")]
        parent_id = int(self._post("/proposals", _proposal_payload(number, items))["id"])
        self._post(f"/proposals/{parent_id}/status", {"version": 1, "to_area": "PRODUCAO", "to_status": "LIBERADO_PRODUCAO", "reason": "Liberacao"})
        started = self._post(f"/production/proposals/{parent_id}/start", {"version": self._version(parent_id)})
        ids = {item["item_number"]: item["id"] for item in started["items"]}
        loads = []
        for n in ("1", "2"):
            self._post(f"/production/proposals/{parent_id}/complete-items", {"version": self._version(parent_id), "item_ids": [ids[n]]})
            child_id = self._children(parent_id)[-1]
            if galvanized:
                child = self.client.get(f"{API}/proposals/{child_id}", headers=self.headers).json()
                load = self._post("/galvanization/loads", {"driver_name": f"Motorista {n}", "expected_return_date": "2026-12-20", "items": [{"proposal_item_id": i["id"], "version": i["version"]} for i in child["items"]]})
                self._post(f"/galvanization/loads/{load['id']}/release", {"version": load["version"]})
                loads.append((load["id"], child_id))
            else:
                self._post(f"/shipping/proposals/{child_id}/start-separation", {"version": self._version(child_id)})
        children = self._children(parent_id)
        self.assertEqual(len(children), 2, children)
        return (parent_id, loads) if galvanized else (parent_id, children)

    def _race(self, first, second, *, pause_on_absorb=False):
        """`first` para logo antes do commit (ou ao comecar a absorver a primeira irma, com a familia ja lida);
        `second` roda em outra sessao. Devolve (second esperou?, resultados)."""

        async def go():
            ready, release = asyncio.Event(), asyncio.Event()
            async with get_sessionmaker()() as one, get_sessionmaker()() as two:
                commit = one.commit

                async def held():
                    ready.set()
                    await release.wait()
                    await commit()

                absorb = service._absorb_rows

                async def held_absorb(session, *args, **kwargs):
                    if session is one and not release.is_set():
                        ready.set()
                        await release.wait()
                    return await absorb(session, *args, **kwargs)

                if not pause_on_absorb:
                    one.commit = held

                async def run(session, call):
                    actor = (await session.execute(select(User).where(User.username == "admin"))).scalar_one()
                    return await call(session, actor)

                with mock.patch.object(service, "_absorb_rows", held_absorb if pause_on_absorb else absorb):
                    return await paired(run, one, two, ready, release, first, second)

        async def paired(run, one, two, ready, release, first, second):
            task_one = asyncio.create_task(run(one, first))
            done, _ = await asyncio.wait({task_one, asyncio.create_task(ready.wait())}, timeout=60, return_when=asyncio.FIRST_COMPLETED)
            if task_one in done:
                task_one.result()
            task_two = asyncio.create_task(run(two, second))
            done, _ = await asyncio.wait({task_two}, timeout=10)
            release.set()
            results = await asyncio.wait_for(asyncio.gather(task_one, task_two, return_exceptions=True), 60)
            return not done, results

        return asyncio.run(go())

    def _expedition_call(self, function, proposal_id):
        payload = ExpeditionItemsRequest(version=self._version(proposal_id))
        return lambda session, actor: function(session, proposal_id, payload, actor, request_id=None)

    def _assert_reborn(self, parent_id):
        parent = self._row(parent_id)
        self.assertEqual((self._children(parent_id), parent.current_area), ([], "EXPEDICAO"))

    def test_duas_ultimas_irmas_separadas_juntas_fazem_a_mae_renascer(self):
        parent_id, (a, b) = self._family("F-SEP")
        waited, results = self._race(self._expedition_call(service.separate_expedition_items, a), self._expedition_call(service.separate_expedition_items, b))
        self.assertFalse([r for r in results if isinstance(r, BaseException)], results)
        self._assert_reborn(parent_id)
        self.assertTrue(waited)

    def test_entrega_na_irma_absorvida_durante_o_renascimento_recebe_conflito(self):
        parent_id, (a, b) = self._family("F-ENT")
        self._post(f"/shipping/proposals/{a}/separate-items", {"version": self._version(a)})
        waited, results = self._race(self._expedition_call(service.separate_expedition_items, b), self._expedition_call(service.deliver_expedition_items, a), pause_on_absorb=True)
        self.assertNotIsInstance(results[0], BaseException, results)
        self.assertEqual(getattr(results[1], "code", results[1]), "PROPOSAL_VERSION_CONFLICT")
        self.assertTrue(waited)
        self._assert_reborn(parent_id)

    def test_retornos_de_galvanizacao_das_duas_irmas_juntos_fazem_a_mae_renascer(self):
        parent_id, loads = self._family("F-GAL", galvanized=True)
        calls = []
        for load_id, child_id in loads:
            version = self.client.get(f"{API}/galvanization/loads/{load_id}", headers=self.headers).json()["version"]
            payload = GalvanizationReturnRequest(version=version, proposal_ids=[child_id])
            calls.append(lambda session, actor, load_id=load_id, payload=payload: service.register_galvanization_return(session, load_id, payload, actor, request_id=None))
        waited, results = self._race(*calls)
        self.assertFalse([r for r in results if isinstance(r, BaseException)], results)
        self._assert_reborn(parent_id)
        self.assertTrue(waited)

    def test_outras_escritas_na_filha_esperam_a_mae(self):
        parent_id, (a, _b) = self._family("F-OUT")

        async def hold_parent(session, actor):
            await service._lock_proposal_row(session, parent_id)
            await session.commit()

        async def load_for_update(session, actor):
            await service._get_production_proposal_for_update(session, a)
            await session.rollback()

        async def remanagement(session, actor):
            await service._locked_remanagement_participants(session, [a])
            await session.rollback()

        for call in (load_for_update, remanagement):
            with self.subTest(call=call.__name__):
                waited, results = self._race(hold_parent, call)
                self.assertTrue(waited, results)
        with self.subTest(call="undo"):
            candidate = self.client.get(f"{API}/proposals/{a}/undo/candidate", headers=self.headers).json()
            payload = ProposalUndoRequest(expected_version=self._version(a), target_request_id=candidate["action"]["request_id"], reason="Engano", idempotency_key="f4b-familia-1")
            waited, results = self._race(hold_parent, lambda session, actor: undo.undo_action(session, a, payload, actor, request_id=None))
            self.assertTrue(waited, results)


if __name__ == "__main__":
    unittest.main()
