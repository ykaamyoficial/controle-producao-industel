"""Fase 4b: permissao negada em cada rota de escrita da fase (caracterizacao; o front so esconde)."""

from __future__ import annotations

import re
import unittest

import fastapi.routing

from api.app.main import create_app
from api.app.modules.auth.permissions import ADMIN_PERMISSION_CODES
from api.tests._warehouse_support import WarehouseApiTestCase, _integration_enabled

API = "/api/v1"


def _rotas(metodo, prefixo, permissao, *caminhos):
    return tuple((metodo, f"{prefixo}{caminho}", permissao) for caminho in caminhos)


ROTAS_ESCRITA: tuple[tuple[str, str, str], ...] = (
    *_rotas("POST", "/inspections", "inspection.edit", "", "/from-proposal", *(
        f"/{{inspection_id}}/{acao}"
        for acao in ("request", "register-pd", "nqt", "decision", "pit", "approve", "reject", "doc", "catch-up", "reschedule-visit", "events/{event_id}/occurred-on")
    )),
    *_rotas("POST", "/warehouse/proposals", "proposals.change_status", "/enter", "/{proposal_id}/status", "/{proposal_id}/stock-deduction"),
    *_rotas("POST", "/production/proposals/{proposal_id}", "production.update", "/start", "/pause", "/resume", "/complete-items"),
    *_rotas("PATCH", "/production/proposals/{proposal_id}", "production.update", "/item-flow", "/item-weights"),
    *_rotas("POST", "/shipping/proposals/{proposal_id}", "expedition.update", "/start-separation", "/separate-items", "/deliver-items"),
    *_rotas("POST", "/logistics", "logistics.edit", "/logs", "/logs/{log_id}/delivery", "/logs/{log_id}/docs", "/logs/{log_id}/approve", "/logs/{log_id}/proposals", "/logs/{log_id}/items/{item_id}/resolve", "/logs/{log_id}/items/{item_id}/remove", "/loads", "/loads/{load_id}/departed", "/loads/{load_id}/logs"),
    *_rotas("PATCH", "/logistics", "logistics.edit", "/logs/{log_id}/dates", "/loads/{load_id}"),
    *_rotas("DELETE", "/logistics", "logistics.edit", "/loads/{load_id}/logs/{log_id}", "/loads/{load_id}"),
    ("POST", "/proposals/{proposal_id}/status", "proposals.change_status"),
    ("POST", "/proposals/{proposal_id}/cancel", "proposals.cancel"),
)

_PREFIXOS = tuple(f"{API}{prefixo}" for prefixo in ("/inspections", "/warehouse", "/logistics", "/production", "/shipping/proposals"))
_AVULSAS = {f"{API}/proposals/{{proposal_id}}/status", f"{API}/proposals/{{proposal_id}}/cancel"}
_DA_F4C = ("/return-to-production", "/deliver-by-remanagement")


def _escritas_do_app() -> set[tuple[str, str]]:
    app = create_app()
    iterar = getattr(fastapi.routing, "iter_route_contexts", None)
    rotas = iterar(app.routes) if iterar else [r for r in app.routes if isinstance(r, fastapi.routing.APIRoute)]
    return {
        (metodo, rota.path)
        for rota in rotas
        if (rota.path.startswith(_PREFIXOS) or rota.path in _AVULSAS) and not rota.path.endswith(_DA_F4C)
        for metodo in (getattr(rota, "methods", None) or ())
        if metodo not in ("GET", "HEAD", "OPTIONS")
    }


class F4bRouteTableTests(unittest.TestCase):
    def test_toda_rota_de_escrita_da_fase_esta_na_tabela(self):
        tabela = [(metodo, f"{API}{caminho}") for metodo, caminho, _ in ROTAS_ESCRITA]
        self.assertEqual(len(tabela), len(set(tabela)))
        self.assertEqual(_escritas_do_app(), set(tabela))


@unittest.skipUnless(_integration_enabled(), "PostgreSQL integration tests require APP_ENV=test and POSTGRES_TEST_DATABASE_URL.")
class F4bPermissionTests(WarehouseApiTestCase):
    def _assert_negado(self, response):
        self.assertEqual((response.status_code, response.json().get("error", {}).get("code")), (403, "PERMISSION_DENIED"), response.text)

    def test_cada_rota_de_escrita_nega_sem_a_permissao(self):
        sem = {}
        for metodo, caminho, permissao in ROTAS_ESCRITA:
            if permissao not in sem:
                sem[permissao] = self._seed_user(f"sem_{permissao.replace('.', '_')}", [c for c in ADMIN_PERMISSION_CODES if c != permissao])
            with self.subTest(rota=f"{metodo} {caminho}"):
                url = API + re.sub(r"\{\w+\}", "1", caminho)
                self._assert_negado(self._request(metodo, url, headers=sem[permissao], json={}))

    def test_iniciar_pela_proposta_exige_proposals_update(self):
        proposal_id = self._make("P-INS")
        inspetor = self._seed_user("inspetor", ["inspection.view", "inspection.edit"])
        self._assert_negado(self._request("POST", f"{API}/inspections/from-proposal", headers=inspetor, json={"proposal_id": proposal_id, "pd_code": "PD1"}))

    def test_desfazer_sem_a_permissao_da_acao_e_negado(self):
        proposal_id = self._make("P-UNDO")
        for url, body in (
            (f"/proposals/{proposal_id}/status", {"version": 1, "to_area": "PRODUCAO", "to_status": "LIBERADO_PRODUCAO", "reason": "Liberacao"}),
            (f"/production/proposals/{proposal_id}/start", {"version": 2}),
        ):
            response = self._request("POST", API + url, json=body)
            self.assertEqual(response.status_code, 200, response.text)
        leitor = self._seed_user("leitor", ["proposals.view"])
        candidate = self._request("GET", f"{API}/proposals/{proposal_id}/undo/candidate", headers=leitor).json()
        self.assertFalse(candidate["can_undo"], candidate)
        body = {"expected_version": self._row(proposal_id).version, "target_request_id": candidate["action"]["request_id"], "reason": "Engano", "idempotency_key": "f4b-undo-1"}
        self._assert_negado(self._request("POST", f"{API}/proposals/{proposal_id}/undo", headers=leitor, json=body))


if __name__ == "__main__":
    unittest.main()
