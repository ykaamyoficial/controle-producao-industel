"""Pergunta ao Almox+ se a senha confere (login central). So biblioteca padrao, como ``dispatcher.py``.

Sem queda para a senha local: qualquer duvida sobre a resposta vira 503. Nada do pedido, da resposta
ou do segredo vai para o log ou para a mensagem de erro; so o status ou a classe da falha.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import urllib.error
import urllib.request
from dataclasses import dataclass
from datetime import datetime
from http.client import HTTPException
from urllib.parse import urlparse

from api.app.core import error_codes
from api.app.core.config import get_settings
from api.app.core.exceptions import ApiError
from api.app.modules.almox_integration.dispatcher import USER_AGENT
from api.app.modules.almox_integration.signing import sign_service

log = logging.getLogger("api.almox")

CAMINHO = "/api/v1/integracoes/producao/credenciais"
TIMEOUT_SECONDS = 8.0
RESULTADOS = ("OK", "INVALIDA", "BLOQUEADA", "INATIVO", "SEM_VINCULO")
_MAX_BYTES = 65536


@dataclass(frozen=True)
class CredenciaisResultado:
    resultado: str
    bloqueado_ate: datetime | None


class _SemRedirecionamento(urllib.request.HTTPRedirectHandler):
    """Redirecionamento vira erro: a assinatura nao segue para outro endereco."""

    def redirect_request(self, *args, **kwargs):
        return None


# ProxyHandler vazio: a senha nunca passa pelo proxy do ambiente.
_opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _SemRedirecionamento())


def _indisponivel(motivo: object) -> ApiError:
    log.warning("almox_login_indisponivel motivo=%s", motivo)
    return ApiError(error_codes.AUTH_SERVICE_UNAVAILABLE, "Servico de login indisponivel. Tente novamente.", status_code=503)


def _post(url: str, corpo: bytes, cabecalhos: dict[str, str]) -> CredenciaisResultado:
    try:
        pedido = urllib.request.Request(url, data=corpo, method="POST", headers=cabecalhos)  # noqa: S310
        with _opener.open(pedido, timeout=TIMEOUT_SECONDS) as resposta:
            if resposta.status != 200:
                raise _indisponivel(resposta.status)
            dados = json.loads(resposta.read(_MAX_BYTES))
        if not isinstance(dados, dict) or dados.get("resultado") not in RESULTADOS:
            raise _indisponivel("resposta_invalida")
        ate = dados.get("bloqueado_ate")
        return CredenciaisResultado(dados["resultado"], datetime.fromisoformat(ate) if ate is not None else None)
    except urllib.error.HTTPError as erro:
        erro.close()
        raise _indisponivel(erro.code) from None
    except (OSError, HTTPException, ValueError, TypeError) as erro:
        raise _indisponivel(type(erro).__name__) from None


async def conferir_credenciais(producao_user_id: int, password: str, *, request_id: str | None) -> CredenciaisResultado:
    settings = get_settings()
    base = settings.almox_internal_base_url.strip().rstrip("/")
    if not settings.almox_service_secret or urlparse(base).scheme not in ("http", "https"):
        raise _indisponivel("sem_configuracao")
    url = base + CAMINHO
    corpo = json.dumps({"producao_user_id": producao_user_id, "password": password}, separators=(",", ":")).encode()
    cabecalhos = {
        "Content-Type": "application/json",
        "User-Agent": USER_AGENT,
        **sign_service(settings.almox_service_secret, "POST", urlparse(url).path, int(time.time()), corpo),
    }
    if request_id:
        cabecalhos["X-Request-ID"] = request_id
    return await asyncio.to_thread(_post, url, corpo, cabecalhos)
