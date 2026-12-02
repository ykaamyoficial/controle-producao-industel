from __future__ import annotations

from fastapi import APIRouter, Depends, Request, status
from fastapi.security import HTTPAuthorizationCredentials
from sqlalchemy.ext.asyncio import AsyncSession

from api.app.core.exceptions import AuthenticationError
from api.app.database.session import get_db_session
from api.app.modules.auth import ip_rate_limit, service
from api.app.modules.auth.dependencies import bearer_scheme, get_current_active_user
from api.app.modules.auth.models import User
from api.app.modules.auth.schemas import LoginRequest, LogoutRequest, RefreshRequest, TokenResponse, UserOut
from api.app.modules.auth.tokens import decode_access_token


router = APIRouter(prefix="/auth", tags=["auth"])


def _ip(request: Request) -> str | None:
    return request.client.host if request.client else None


@router.post("/login", response_model=TokenResponse)
async def login(payload: LoginRequest, request: Request, session: AsyncSession = Depends(get_db_session)):
    ip = _ip(request)
    slot = ip_rate_limit.reserve(ip)  # antes do await: a rajada simultanea ja encontra as vagas ocupadas
    try:
        response = await service.login(
            session,
            payload.username,
            payload.password,
            request_id=getattr(request.state, "request_id", None),
            ip_address=ip,
            user_agent=request.headers.get("user-agent"),
        )
    except AuthenticationError:
        raise  # falha de credencial: a reserva fica e conta
    except BaseException:
        ip_rate_limit.release(ip, slot)
        raise
    ip_rate_limit.release(ip, slot)
    return response


@router.post("/refresh", response_model=TokenResponse)
async def refresh(payload: RefreshRequest, request: Request, session: AsyncSession = Depends(get_db_session)):
    return await service.refresh(
        session,
        payload.refresh_token,
        request_id=getattr(request.state, "request_id", None),
        ip_address=_ip(request),
        user_agent=request.headers.get("user-agent"),
    )


@router.post("/logout", status_code=status.HTTP_204_NO_CONTENT)
async def logout(
    payload: LogoutRequest,
    request: Request,
    current_user: User = Depends(get_current_active_user),
    credentials: HTTPAuthorizationCredentials = Depends(bearer_scheme),
    session: AsyncSession = Depends(get_db_session),
):
    sid = decode_access_token(credentials.credentials).get("sid")
    await service.logout(
        session,
        payload.refresh_token,
        current_user,
        session_id=int(sid) if sid is not None else None,
        request_id=getattr(request.state, "request_id", None),
    )


@router.post("/logout-all", status_code=status.HTTP_204_NO_CONTENT)
async def logout_all(
    request: Request,
    current_user: User = Depends(get_current_active_user),
    session: AsyncSession = Depends(get_db_session),
):
    await service.logout_all(session, current_user, request_id=getattr(request.state, "request_id", None))


@router.get("/me", response_model=UserOut)
async def me(current_user: User = Depends(get_current_active_user)):
    return service.public_user(current_user)
