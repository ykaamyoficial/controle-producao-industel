"""Catalogo de acoes da producao e permissao negada por acao (fusao, F3-T2, CA3). Roda sem banco."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace

import fastapi.routing
import pytest

from api.app.core.exceptions import ApiError, PermissionDeniedError
from api.app.main import create_app
from api.app.modules.auth.acoes import ACTION_CODES, ACTIONS, MODULE_LABELS, action_catalog
from api.app.modules.auth.dependencies import require_any_permission
from api.app.modules.auth.permissions import OFFICIAL_PERMISSIONS
from api.app.modules.chat import service as chat_service


def _falso(codes):
    permissions = [SimpleNamespace(code=code, active=True) for code in codes]
    return SimpleNamespace(id=1, active=True, is_superuser=False, roles=[SimpleNamespace(active=True, permissions=permissions)])


def _dependencias(dependant):
    for sub in dependant.dependencies:
        if hasattr(sub.call, "__permissions__"):
            yield sub.call
        yield from _dependencias(sub)


def _coletar():
    app = create_app()
    iterar = getattr(fastapi.routing, "iter_route_contexts", None)
    rotas = iterar(app.routes) if iterar else [r for r in app.routes if isinstance(r, fastapi.routing.APIRoute)]
    pares = []
    for rota in rotas:
        dependant = getattr(rota, "dependant", None)
        if dependant is None:
            continue
        nome = f"{','.join(sorted(getattr(rota, 'methods', None) or ['WS']))} {rota.path}"
        pares.extend((nome, dependencia) for dependencia in _dependencias(dependant))
    return pares


PARES = _coletar()
COBRADOS = {code for _rota, dependencia in PARES for code in dependencia.__permissions__}


def _cobra(dependencia, codes):
    """A dependencia pertence a acao: so usa codigos dela, ou exige todos eles junto de outros."""
    exigidos = set(dependencia.__permissions__)
    return exigidos <= codes or (getattr(dependencia, "__require_all__", False) and codes <= exigidos)


CASOS = [
    pytest.param(dependencia, set(acao.codes), id=f"{acao.key} {rota}")
    for acao in ACTIONS
    for rota, dependencia in PARES
    if _cobra(dependencia, set(acao.codes))
]


def test_coletor_enxerga_a_api():
    assert len(PARES) > 100


def test_todo_codigo_esta_em_exatamente_uma_acao():
    codes = [code for acao in ACTIONS for code in acao.codes]
    assert len(codes) == len(set(codes))
    assert ACTION_CODES == {code for code, _name, _module in OFFICIAL_PERMISSIONS}


def test_area_da_acao_e_o_modulo_do_codigo():
    modulos = {code: module for code, _name, module in OFFICIAL_PERMISSIONS}
    chaves = {acao.key for acao in ACTIONS}
    assert len(chaves) == len(ACTIONS)
    for acao in ACTIONS:
        assert acao.area in MODULE_LABELS
        assert acao.key.startswith(f"{acao.area}.")
        assert set(acao.requires) <= chaves
        for code in acao.codes:
            assert modulos[code] == acao.area, code
    area_de = {code: acao.area for acao in ACTIONS for code in acao.codes}
    assert {area_de[c] for c in area_de if c.startswith("proposal_items.")} == {"proposals"}
    assert area_de["permissions.view"] == "roles"


def test_todo_codigo_cobrado_esta_no_catalogo():
    assert COBRADOS <= ACTION_CODES


def test_todo_codigo_tem_rota():
    assert ACTION_CODES - COBRADOS == {"chat.view_finalized", "chat.admin"}


def test_toda_acao_tem_um_caso_de_negacao():
    cobertos = {caso.id.split(" ", 1)[0] for caso in CASOS}
    assert {acao.key for acao in ACTIONS} - cobertos == {"chat.finalizadas", "chat.administrar"}


@pytest.mark.parametrize(("dependencia", "codes"), CASOS)
def test_negado_sem_a_acao(dependencia, codes):
    sem = _falso(ACTION_CODES - (codes & set(dependencia.__permissions__)))
    with pytest.raises(PermissionDeniedError):
        asyncio.run(dependencia(current_user=sem))


@pytest.mark.parametrize(("dependencia", "codes"), CASOS)
def test_com_tudo_passa(dependencia, codes):
    usuario = _falso(ACTION_CODES)
    assert asyncio.run(dependencia(current_user=usuario)) is usuario


def test_dependencia_de_qualquer_um():
    dependencia = require_any_permission("production.view", "logistics.view")
    assert dependencia.__permissions__ == ("production.view", "logistics.view")
    with pytest.raises(PermissionDeniedError):
        asyncio.run(dependencia(current_user=_falso(ACTION_CODES - set(dependencia.__permissions__))))
    usuario = _falso(["production.view"])
    assert asyncio.run(dependencia(current_user=usuario)) is usuario


def test_chat_view_finalized_cobrado_no_servico():
    assert chat_service.actor_can_view_finalized(_falso(ACTION_CODES - {"chat.view_finalized"})) is False


def test_chat_admin_cobrado_no_servico():
    anexo_de_outro = SimpleNamespace(uploaded_by=999, message=SimpleNamespace(author_user_id=999))
    with pytest.raises(ApiError) as erro:
        chat_service._ensure_can_delete_attachment(_falso(ACTION_CODES - {"chat.admin"}), anexo_de_outro)
    assert erro.value.status_code == 403


def test_rota_de_acoes_exige_permissions_view():
    cobrado = [d.__permissions__ for rota, d in PARES if rota == "GET /api/v1/permissions/actions"]
    assert cobrado == [("permissions.view",)]


def test_catalogo_filtra_inativos():
    areas = action_catalog(["production.view"])
    assert [(area["key"], area["label"]) for area in areas] == [("production", "Produção")]
    assert [(acao["key"], acao["codes"]) for acao in areas[0]["actions"]] == [("production.ver", ["production.view"])]
