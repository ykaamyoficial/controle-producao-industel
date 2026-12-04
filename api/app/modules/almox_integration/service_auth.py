"""Credencial entre servidores: so o backend do Almox+, pela rede interna, chama as rotas de servico.

O segredo (``ALMOX_SERVICE_SECRET``) permite agir como qualquer usuario, por isso e outro que o da
integracao e por isso pedido que passou por proxy (internet) nem chega a conferir a assinatura.
"""

from __future__ import annotations

from collections.abc import Mapping

from fastapi import Request

from api.app.core import error_codes
from api.app.core.config import get_settings
from api.app.core.exceptions import ApiError, AuthenticationError
from api.app.modules.almox_integration.signing import verify_service

# O rewrite do Next sempre poe x-forwarded-host; o cloudflared poe cf-*. Entre conteineres nao ha nenhum.
CABECALHOS_DE_PROXY = ("x-forwarded-for", "x-forwarded-host", "cf-connecting-ip", "cf-ray")


def veio_de_proxy(headers: Mapping[str, str]) -> bool:
    return any(cabecalho in headers for cabecalho in CABECALHOS_DE_PROXY)


async def require_service_signature(request: Request) -> None:
    if veio_de_proxy(request.headers):
        raise ApiError(error_codes.NOT_FOUND, "Rota nao encontrada.", status_code=404)
    settings = get_settings()
    segredos = [s for s in (settings.almox_service_secret, settings.almox_service_secret_previous) if s]
    if not segredos:
        raise ApiError(error_codes.CONFIGURATION_ERROR, "A integracao com o Almox+ nao esta ativada.", status_code=503)
    if not verify_service(
        segredos,
        request.method,
        request.url.path,
        request.headers.get("X-Timestamp", ""),
        request.headers.get("X-Signature", ""),
        await request.body(),
    ):
        raise AuthenticationError(error_codes.TOKEN_INVALID, "Assinatura invalida.")
