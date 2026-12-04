from __future__ import annotations

from collections.abc import Callable, Mapping
from typing import Any

from fastapi import Depends, Request, WebSocket
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from api.app.core import error_codes
from api.app.core.config import get_settings
from api.app.core.exceptions import ApiError, AuthenticationError, PermissionDeniedError
from api.app.database.session import get_db_session
from api.app.modules.almox_integration.service_auth import veio_de_proxy
from api.app.modules.auth import repository
from api.app.modules.auth.models import User
from api.app.modules.auth.service import effective_permissions
from api.app.modules.auth.tokens import SERVICE_ACTOR, decode_access_token


bearer_scheme = HTTPBearer(auto_error=False)

# O que um usuario com troca de senha pendente ainda alcanca.
PASSWORD_CHANGE_FREE_PREFIX = "/api/v1/auth/"
PASSWORD_CHANGE_FREE_PATHS = frozenset({"/api/v1/users/me", "/api/v1/users/me/change-password"})


async def ensure_session_active(session: AsyncSession, user_id: int, payload: Mapping[str, Any]) -> None:
    """Token com `sid` morre junto com a sessao. Sem `sid` nao ha o que conferir.

    Token de servico nunca passa aqui: quem o aceita (`get_current_user*`) confere o proxy e nem chama
    esta funcao; os outros caminhos que decodificam o token por conta propria o recusam."""
    if payload.get("act") == SERVICE_ACTOR:
        raise AuthenticationError(error_codes.TOKEN_INVALID, "Token invalido.")
    sid = payload.get("sid")
    if sid is not None and not await repository.session_family_active(session, user_id, int(sid)):
        raise AuthenticationError(error_codes.TOKEN_REVOKED, "Sessao expirada ou revogada.")


def _must_change_password(user: User) -> bool:
    # com o login central a senha e trocada no Almox+: cobrar aqui deixaria a pessoa presa
    return bool(user.password_must_change) and not get_settings().almox_login_enabled


async def get_current_user(
    request: Request,
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    session: AsyncSession = Depends(get_db_session),
) -> User:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise AuthenticationError(error_codes.TOKEN_INVALID, "Token ausente ou invalido.")
    payload = decode_access_token(credentials.credentials)
    service_token = payload.get("act") == SERVICE_ACTOR
    # token de servico so vale em chamada direta do backend do Almox+, nunca pela internet
    if service_token and veio_de_proxy(request.headers):
        raise AuthenticationError(error_codes.TOKEN_INVALID, "Token invalido.")
    user = await repository.get_user_by_id(session, int(payload["sub"]))
    if user is None:
        raise AuthenticationError(error_codes.TOKEN_INVALID, "Token invalido.")
    if service_token:
        # sem sessao para conferir e sem troca obrigatoria; usuario inativo continua barrado adiante
        return user
    await ensure_session_active(session, user.id, payload)
    path = request.url.path
    # Inativo segue adiante para receber ACCOUNT_INACTIVE.
    if (
        user.active
        and _must_change_password(user)
        and not path.startswith(PASSWORD_CHANGE_FREE_PREFIX)
        and path not in PASSWORD_CHANGE_FREE_PATHS
    ):
        raise ApiError(error_codes.PASSWORD_CHANGE_REQUIRED, "Troque sua senha para continuar.", status_code=403)
    return user


async def get_current_active_user(current_user: User = Depends(get_current_user)) -> User:
    if not current_user.active:
        raise AuthenticationError(error_codes.ACCOUNT_INACTIVE, "Conta inativa.")
    return current_user


async def require_superuser(current_user: User = Depends(get_current_active_user)) -> User:
    if not current_user.is_superuser:
        raise PermissionDeniedError()
    return current_user


def require_permission(permission: str) -> Callable:
    async def dependency(current_user: User = Depends(get_current_active_user)) -> User:
        permissions = effective_permissions(current_user)
        if not current_user.is_superuser and permission not in permissions:
            raise PermissionDeniedError()
        return current_user

    dependency.__permissions__ = (permission,)
    return dependency


def require_any_permission(*required: str) -> Callable:
    async def dependency(current_user: User = Depends(get_current_active_user)) -> User:
        permissions = effective_permissions(current_user)
        if not current_user.is_superuser and not any(permission in permissions for permission in required):
            raise PermissionDeniedError()
        return current_user

    dependency.__permissions__ = required
    return dependency


def require_all_permissions(*required: str) -> Callable:
    async def dependency(current_user: User = Depends(get_current_active_user)) -> User:
        permissions = effective_permissions(current_user)
        if not current_user.is_superuser and not all(permission in permissions for permission in required):
            raise PermissionDeniedError()
        return current_user

    dependency.__permissions__ = required
    dependency.__require_all__ = True
    return dependency


async def get_current_user_ws(websocket: WebSocket, session: AsyncSession) -> tuple[User, int] | None:
    """Autentica uma conexao websocket a partir do header Authorization do
    handshake. Nao usa Depends()/HTTPBearer (nao se comportam da mesma forma
    numa rota WebSocket) nem levanta excecao — quem chama decide como fechar
    a conexao, chamado manualmente antes de aceitar o socket.

    Devolve tambem o `exp` (unix timestamp) do access token: a conexao fica
    aberta bem mais tempo que a validade do token (ETAPA 7 — so autentica
    no handshake), entao quem chama usa esse valor pra fechar a conexao
    quando o token expirar, forcando o cliente a reconectar com um token
    novo em vez de manter um socket "autenticado" com credencial vencida."""
    auth_header = websocket.headers.get("authorization")
    if not auth_header or not auth_header.lower().startswith("bearer "):
        return None
    token = auth_header[7:].strip()
    if not token:
        return None
    try:
        payload = decode_access_token(token)
        service_token = payload.get("act") == SERVICE_ACTOR
        if service_token and veio_de_proxy(websocket.headers):
            return None
        user = await repository.get_user_by_id(session, int(payload["sub"]))
        if user is not None and not service_token:
            await ensure_session_active(session, user.id, payload)
    except Exception:
        return None
    if user is None or not user.active or (not service_token and _must_change_password(user)):
        return None
    expires_at = payload.get("exp")
    if not isinstance(expires_at, (int, float)):
        return None
    return user, int(expires_at)


def user_has_permission(user: User, permission: str) -> bool:
    return user.is_superuser or permission in effective_permissions(user)
