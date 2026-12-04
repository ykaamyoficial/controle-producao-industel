"""Credencial entre servidores (contrato, secao 3): assinatura HMAC e guarda contra a internet. Sem banco."""

from __future__ import annotations

import time

import pytest
from fastapi import Depends, FastAPI
from fastapi.testclient import TestClient
from pydantic import ValidationError

from api.app.core.config import Settings, get_settings
from api.app.core.exceptions import install_exception_handlers
from api.app.modules.almox_integration.service_auth import CABECALHOS_DE_PROXY, require_service_signature
from api.app.modules.almox_integration.signing import sign_service, verify_service

SEGREDO = "segredo-de-servico-de-teste-com-mais-de-32"
ANTERIOR = "segredo-de-servico-anterior-com-mais-de-32"
CAMINHO = "/api/v1/integrations/almox/token"
CORPO = b'{"producao_user_id":7}'


@pytest.fixture
def cliente(monkeypatch):
    monkeypatch.setenv("ALMOX_SERVICE_SECRET", SEGREDO)
    monkeypatch.setenv("ALMOX_SERVICE_SECRET_PREVIOUS", ANTERIOR)
    get_settings.cache_clear()
    app = FastAPI()
    install_exception_handlers(app)

    @app.post(CAMINHO, dependencies=[Depends(require_service_signature)])
    async def rota():
        return {"ok": True}

    yield TestClient(app)
    get_settings.cache_clear()


def _chamar(cliente, segredo=SEGREDO, *, extras=None, corpo=CORPO):
    cabecalhos = sign_service(segredo, "POST", CAMINHO, int(time.time()), CORPO)
    return cliente.post(CAMINHO, content=corpo, headers={**cabecalhos, **(extras or {})})


def test_vetor_comum():
    segredo = "x" * 32
    cabecalhos = sign_service(segredo, "POST", CAMINHO, 1700000000, CORPO)
    assert cabecalhos == {
        "X-Timestamp": "1700000000",
        "X-Signature": "sha256=d5cebe309832741927e77c31473f625380482e3657a562651464c3ecfd411246",
    }
    assinatura = cabecalhos["X-Signature"]
    conferir = lambda segredos, metodo="POST", caminho=CAMINHO, agora=1700000000: verify_service(
        segredos, metodo, caminho, "1700000000", assinatura, CORPO, agora=agora
    )
    assert conferir([segredo])
    assert conferir(["", ANTERIOR, segredo])
    assert not conferir([])
    assert not conferir([""])
    assert not conferir([segredo], metodo="GET")
    assert not conferir([segredo], caminho=CAMINHO + "x")
    assert not conferir([segredo], agora=1700000301)


def test_assinatura_certa_passa(cliente):
    assert _chamar(cliente).status_code == 200


@pytest.mark.parametrize("cabecalho", CABECALHOS_DE_PROXY)
def test_proxy_recebe_404(cliente, cabecalho):
    resposta = _chamar(cliente, extras={cabecalho: "1.2.3.4"})
    assert resposta.status_code == 404
    assert resposta.json()["error"]["code"] == "NOT_FOUND"


def test_sem_segredo_503(cliente, monkeypatch):
    monkeypatch.setenv("ALMOX_SERVICE_SECRET", "")
    monkeypatch.setenv("ALMOX_SERVICE_SECRET_PREVIOUS", "")
    get_settings.cache_clear()
    resposta = _chamar(cliente)
    assert resposta.status_code == 503
    assert resposta.json()["error"]["code"] == "CONFIGURATION_ERROR"


def test_assinatura_errada_401(cliente):
    for resposta in (
        _chamar(cliente, "outro-segredo-de-teste-com-mais-de-32-xx"),
        _chamar(cliente, corpo=b'{"producao_user_id":8}'),
        cliente.post(CAMINHO, content=CORPO),
    ):
        assert resposta.status_code == 401
        assert resposta.json()["error"]["code"] == "TOKEN_INVALID"


def test_segredo_anterior_aceito(cliente):
    assert _chamar(cliente, ANTERIOR).status_code == 200


@pytest.mark.parametrize("variavel", ["ALMOX_SERVICE_SECRET", "ALMOX_SERVICE_SECRET_PREVIOUS"])
def test_segredo_curto_ou_igual_ao_de_integracao_recusado(variavel):
    integracao = "segredo-da-integracao-com-mais-de-32-caracteres"
    for valor in ("curto-demais", integracao):
        with pytest.raises(ValidationError) as erro:
            Settings(_env_file=None, ALMOX_INTEGRATION_SECRET=integracao, **{variavel: valor})
        # a mensagem de subida vai para o log: nunca pode trazer o segredo
        assert valor not in str(erro.value) and integracao not in str(erro.value)
    vazio = Settings(_env_file=None, ALMOX_INTEGRATION_SECRET=integracao, **{variavel: ""})
    assert vazio.almox_login_enabled is False
