"""Fase 4c: permissao negada em cada rota de escrita da fase (caracterizacao; o front so esconde)."""

from __future__ import annotations

import re
import unittest

import fastapi.routing

from api.app.main import create_app
from api.app.modules.auth.permissions import ADMIN_PERMISSION_CODES
from api.tests._warehouse_support import WarehouseApiTestCase, _integration_enabled
from api.tests.test_f4b_permissions import ROTAS_ESCRITA as ROTAS_F4B
from api.tests.test_f4b_permissions import _rotas

API = "/api/v1"

ROTAS_ESCRITA: tuple[tuple[str, str, str], ...] = (
    *_rotas("POST", "/galvanization/loads", "galvanization.update", "", "/{load_id}/release", "/{load_id}/returns", "/{load_id}/close"),
    ("PATCH", "/galvanization/loads/{load_id}", "galvanization.update"),
    *_rotas("POST", "/fiscal", "fiscal.register_emission", "/records/{fiscal_record_id}/invoices", "/emissions/batch", "/invoices/{invoice_id}/correct", "/records/{fiscal_record_id}/withdrawal"),
    *_rotas("POST", "/fiscal", "fiscal.cancel_link", "/invoices/{invoice_id}/cancel", "/invoice-items/{invoice_item_id}/cancel"),
    *_rotas("POST", "/shipping", "expedition.update", "/remanagements", "/remanagements/preview", "/remanagements/availability", "/remanagements/compensation-plan", "/remanagements/review", "/remanagements/confirm", "/proposals/{proposal_id}/deliver-by-remanagement", "/proposals/{proposal_id}/return-to-production"),
)

CORRECAO = (
    ("GET", "/proposals/1/administrative-corrections/options"),
    ("POST", "/proposals/1/administrative-corrections/preview"),
    ("POST", "/proposals/1/administrative-correction"),
)

_PREFIXOS = tuple(f"{API}{prefixo}" for prefixo in ("/galvanization", "/fiscal", "/shipping"))


def _escritas_do_app() -> set[tuple[str, str]]:
    app = create_app()
    iterar = getattr(fastapi.routing, "iter_route_contexts", None)
    rotas = iterar(app.routes) if iterar else [r for r in app.routes if isinstance(r, fastapi.routing.APIRoute)]
    da_f4b = {(metodo, f"{API}{caminho}") for metodo, caminho, _ in ROTAS_F4B}
    return {
        (metodo, rota.path)
        for rota in rotas
        if rota.path.startswith(_PREFIXOS)
        for metodo in (getattr(rota, "methods", None) or ())
        if metodo not in ("GET", "HEAD", "OPTIONS")
    } - da_f4b


class F4cRouteTableTests(unittest.TestCase):
    def test_toda_rota_de_escrita_da_fase_esta_na_tabela(self):
        tabela = [(metodo, f"{API}{caminho}") for metodo, caminho, _ in ROTAS_ESCRITA]
        self.assertEqual(len(tabela), len(set(tabela)))
        self.assertEqual(_escritas_do_app(), set(tabela))


@unittest.skipUnless(_integration_enabled(), "PostgreSQL integration tests require APP_ENV=test and POSTGRES_TEST_DATABASE_URL.")
class F4cPermissionTests(WarehouseApiTestCase):
    def _assert_negado(self, response):
        self.assertEqual((response.status_code, response.json().get("error", {}).get("code")), (403, "PERMISSION_DENIED"), response.text)

    def test_cada_rota_nega_sem_a_permissao(self):
        sem = {}
        for metodo, caminho, permissao in ROTAS_ESCRITA:
            if permissao not in sem:
                sem[permissao] = self._seed_user(f"sem_{permissao.replace('.', '_')}", [c for c in ADMIN_PERMISSION_CODES if c != permissao])
            with self.subTest(rota=f"{metodo} {caminho}"):
                url = API + re.sub(r"\{\w+\}", "1", caminho)
                self._assert_negado(self._request(metodo, url, headers=sem[permissao], json={}))

    def test_correcao_exige_superusuario(self):
        comum = self._seed_user("comum", list(ADMIN_PERMISSION_CODES))
        for metodo, caminho in CORRECAO:
            with self.subTest(rota=f"{metodo} {caminho}"):
                response = self._request(metodo, API + caminho, headers=comum, json={})
                self.assertEqual(response.status_code, 403, response.text)

    def test_cancelar_nota_exige_cancel_link(self):
        emissor = self._seed_user("emissor", ["fiscal.view", "fiscal.register_emission"])
        self._assert_negado(self._request("POST", f"{API}/fiscal/invoices/1/cancel", headers=emissor, json={}))
