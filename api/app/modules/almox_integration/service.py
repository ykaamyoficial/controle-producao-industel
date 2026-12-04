"""O que o Almox+ pede em nome de um usuario da producao: um token curto e o fim das sessoes."""

from __future__ import annotations

from sqlalchemy.ext.asyncio import AsyncSession

from api.app.core import error_codes
from api.app.core.config import get_settings
from api.app.core.exceptions import ApiError, AuthConfigurationError
from api.app.modules.almox_integration.schemas import TokenServicoOut
from api.app.modules.auth import repository
from api.app.modules.auth.service import public_user
from api.app.modules.auth.tokens import SERVICE_TOKEN_SECONDS, create_service_token


async def emitir_token(session: AsyncSession, producao_user_id: int) -> TokenServicoOut:
    if not get_settings().auth_ready:
        raise AuthConfigurationError()
    user = await repository.get_user_by_id(session, producao_user_id)
    if user is None:
        raise ApiError(error_codes.USER_NOT_FOUND, "Usuario nao encontrado.", status_code=404)
    if not user.active:
        raise ApiError(error_codes.ACCOUNT_INACTIVE, "Conta inativa.", status_code=403)
    token, _expires_at = create_service_token(user.id)
    return TokenServicoOut(access_token=token, expires_in=SERVICE_TOKEN_SECONDS, user=public_user(user))


async def revogar_sessoes(session: AsyncSession, user_id: int, motivo: str) -> None:
    """Repetivel: usuario inexistente tambem e sucesso (o Almox+ repete ate confirmar)."""
    if await repository.lock_user(session, user_id) is None:
        return
    await repository.revoke_user_sessions(session, user_id, f"almox_{motivo}")
    event = await repository.create_security_event(
        session, "SESSIONS_REVOKED_BY_ALMOX", actor_user_id=None, target_user_id=user_id, details={"motivo": motivo}
    )
    # hora tirada ja com o lock: o login em andamento compara com ela (revoked_by_almox_since)
    event.created_at = await repository.db_now(session)
    await session.commit()
