from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import Select, func, or_, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased, selectinload

from api.app.modules.auth.models import AuthSession, Permission, Role, RolePermission, SecurityEvent, User, UserRole
from api.app.modules.notifications.models import NotificationDevice


def normalize_username(username: str) -> str:
    return " ".join(str(username or "").strip().lower().split())


async def get_user_by_username(session: AsyncSession, username: str) -> User | None:
    stmt = (
        select(User)
        .options(selectinload(User.roles).selectinload(Role.permissions))
        .where(func.lower(User.username) == normalize_username(username))
        .execution_options(populate_existing=True)
    )
    return (await session.execute(stmt)).scalars().first()


async def get_user_by_id(session: AsyncSession, user_id: int) -> User | None:
    stmt = (
        select(User)
        .options(selectinload(User.roles).selectinload(Role.permissions))
        .where(User.id == user_id)
        .execution_options(populate_existing=True)
    )
    return (await session.execute(stmt)).scalars().first()


async def get_role(session: AsyncSession, role_id: int) -> Role | None:
    return await session.get(Role, role_id, options=[selectinload(Role.permissions)])


async def get_permission(session: AsyncSession, permission_id: int) -> Permission | None:
    return await session.get(Permission, permission_id)


async def get_permission_by_code(session: AsyncSession, code: str) -> Permission | None:
    return (await session.execute(select(Permission).where(Permission.code == code))).scalars().first()


async def user_permissions(user: User) -> set[str]:
    if user.is_superuser:
        return {"*"}
    permissions: set[str] = set()
    for role in user.roles:
        if not role.active:
            continue
        for permission in role.permissions:
            if permission.active:
                permissions.add(permission.code)
    return permissions


async def active_admin_count(session: AsyncSession, exclude_user_id: int | None = None) -> int:
    stmt: Select = select(func.count()).select_from(User).where(User.active.is_(True), User.is_superuser.is_(True))
    if exclude_user_id is not None:
        stmt = stmt.where(User.id != exclude_user_id)
    return int((await session.execute(stmt)).scalar_one())


async def create_security_event(
    session: AsyncSession,
    event_type: str,
    *,
    actor_user_id: int | None,
    target_user_id: int | None = None,
    request_id: str | None = None,
    ip_address: str | None = None,
    user_agent: str | None = None,
    success: bool = True,
    details: dict | None = None,
) -> SecurityEvent:
    event = SecurityEvent(
        event_type=event_type,
        actor_user_id=actor_user_id,
        target_user_id=target_user_id,
        request_id=request_id,
        ip_address=ip_address,
        user_agent=user_agent,
        success=success,
        details=details or None,
    )
    session.add(event)
    return event


async def lock_user(session: AsyncSession, user_id: int) -> User | None:
    """Serializa renovacao e revogacao: em READ COMMITTED o UPDATE da revogacao nao enxerga a
    sessao que um refresh ainda aberto inseriu. Pegar antes de travar qualquer linha de sessao.
    FOR NO KEY UPDATE para nao colidir com o lock que as chaves estrangeiras poem no usuario."""
    stmt = (
        select(User)
        .options(selectinload(User.roles).selectinload(Role.permissions))
        .where(User.id == user_id)
        .with_for_update(key_share=True)
        .execution_options(populate_existing=True)
    )
    return (await session.execute(stmt)).scalars().first()


async def db_now(session: AsyncSession) -> datetime:
    """Relogio do banco no instante da chamada (``now()`` ficaria parado no inicio da transacao)."""
    return (await session.execute(select(func.clock_timestamp()))).scalar_one()


async def revoked_by_almox_since(session: AsyncSession, user_id: int, desde: datetime) -> bool:
    stmt = (
        select(SecurityEvent.id)
        .where(
            SecurityEvent.event_type == "SESSIONS_REVOKED_BY_ALMOX",
            SecurityEvent.target_user_id == user_id,
            SecurityEvent.created_at >= desde,
        )
        .limit(1)
    )
    return (await session.execute(stmt)).first() is not None


async def revoke_user_sessions(session: AsyncSession, user_id: int, reason: str) -> None:
    await lock_user(session, user_id)
    await session.execute(
        update(AuthSession)
        .where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None))
        .values(revoked_at=datetime.now(UTC), revoke_reason=reason)
    )
    # A credencial do agente de avisos acompanha a conta: desativar, excluir,
    # redefinir senha ou "sair de todos" tambem silencia os avisos do Windows.
    await session.execute(
        update(NotificationDevice)
        .where(NotificationDevice.user_id == user_id, NotificationDevice.revoked_at.is_(None))
        .values(revoked_at=datetime.now(UTC), revoke_reason=reason)
    )


async def session_family_active(session: AsyncSession, user_id: int, session_id: int) -> bool:
    """Confere a familia, nao so a linha: a renovacao revoga a linha antiga e cria outra na mesma familia."""
    current = aliased(AuthSession)
    sibling = aliased(AuthSession)
    stmt = (
        select(sibling.id)
        .join(current, current.token_family == sibling.token_family)
        .where(
            current.id == session_id,
            current.user_id == user_id,
            sibling.user_id == user_id,
            sibling.revoked_at.is_(None),
            sibling.expires_at > datetime.now(UTC),
        )
        .limit(1)
    )
    return (await session.execute(stmt)).first() is not None


async def revoke_session_families(
    session: AsyncSession, user_id: int, reason: str, *, session_id: int | None, refresh_token_hash: str | None
) -> None:
    targets = []
    if session_id is not None:
        targets.append(AuthSession.id == session_id)
    if refresh_token_hash is not None:
        targets.append(AuthSession.refresh_token_hash == refresh_token_hash)
    if not targets:
        return
    await lock_user(session, user_id)
    families = select(AuthSession.token_family).where(AuthSession.user_id == user_id, or_(*targets))
    await session.execute(
        update(AuthSession)
        .where(AuthSession.user_id == user_id, AuthSession.revoked_at.is_(None), AuthSession.token_family.in_(families))
        .values(revoked_at=datetime.now(UTC), revoke_reason=reason)
        .execution_options(synchronize_session=False)
    )
