"""Superadmin sessions (SS-01..SS-09, SS-11, SA-08). Separate from visitor sessions:
other tables, other token prefixes, shorter lives. Only token hashes are stored.

A session ends 15 minutes after the last request with an access token, and 8 hours after
sign-in. Refreshing alone is not activity: a forgotten tab that only refreshes ends too.
Rotation works as for visitors: the new pair is derived from the old refresh token, so
two tabs refreshing at once get the same pair, and later reuse ends the session.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Request

from app.core.access import Access, bearer_token, register_access
from app.core.bff import RequestMeta
from app.core.clock import Clock
from app.core.config import Settings
from app.core.db import SessionDep
from app.core.errors import ErrorCode, ForbiddenError, UnauthorizedError
from app.core.security import (
    IssuedTokens,
    TokenPrefix,
    derive_token,
    hash_token,
    ip_prefix,
    new_token,
)
from app.modules.admins.models import AdminSession, AdminSessionToken, AdminUser
from app.modules.admins.repository import AdminRepository

ACCESS_LIFETIME = timedelta(minutes=5)
REFRESH_GRACE = timedelta(seconds=30)


@dataclass(frozen=True)
class CurrentAdmin:
    admin: AdminUser
    session: AdminSession


class RefreshReusedError(UnauthorizedError):
    """An old refresh token came back: it was stolen or replayed. The client sees an
    expired session; the caller ends the session and records it."""

    def __init__(self, session: AdminSession, admin: AdminUser) -> None:
        super().__init__(code=ErrorCode.SESSION_EXPIRED)
        self.session = session
        self.admin = admin


def _expired() -> UnauthorizedError:
    return UnauthorizedError(code=ErrorCode.SESSION_EXPIRED)


class AdminSessionService:
    """Session rules. Callers commit."""

    def __init__(self, repo: AdminRepository, settings: Settings, clock: Clock) -> None:
        self.repo = repo
        self.settings = settings
        self.clock = clock

    async def _store_pair(
        self,
        session: AdminSession,
        access: str,
        refresh: str,
        now: datetime,
        parent_id: UUID | None = None,
    ) -> IssuedTokens:
        """The refresh token lives as long as the session may; the idle limit is checked
        when it is used."""
        tokens = IssuedTokens(
            access,
            min(now + ACCESS_LIFETIME, session.absolute_expires_at),
            refresh,
            session.absolute_expires_at,
        )
        for kind, token, expires_at in (
            ("access", access, tokens.access_expires_at),
            ("refresh", refresh, tokens.refresh_expires_at),
        ):
            await self.repo.add_token(
                session_id=session.id,
                kind=kind,
                token_hash=hash_token(token),
                expires_at=expires_at,
                now=now,
                parent_id=parent_id,
            )
        return tokens

    async def create(
        self, admin: AdminUser, meta: RequestMeta
    ) -> tuple[AdminSession, IssuedTokens]:
        now = self.clock.now()
        session = await self.repo.add_session(
            admin_id=admin.id,
            now=now,
            absolute_expires_at=now + timedelta(hours=self.settings.admin_absolute_hours),
            user_agent=meta.user_agent,
            ip_prefix=ip_prefix(meta.client_ip),
        )
        tokens = await self._store_pair(
            session,
            new_token(TokenPrefix.ADMIN_ACCESS),
            new_token(TokenPrefix.ADMIN_REFRESH),
            now,
        )
        return session, tokens

    def idle_expires_at(self, session: AdminSession) -> datetime:
        idle = session.last_seen_at + timedelta(minutes=self.settings.admin_idle_minutes)
        return min(idle, session.absolute_expires_at)

    def _is_open(self, session: AdminSession, admin: AdminUser) -> bool:
        return (
            session.revoked_at is None
            and admin.status == "active"
            and self.clock.now() < self.idle_expires_at(session)
        )

    async def open_of(self, admin_id: UUID) -> list[AdminSession]:
        now = self.clock.now()
        idle_since = now - timedelta(minutes=self.settings.admin_idle_minutes)
        return await self.repo.open_sessions(admin_id, now=now, idle_since=idle_since)

    async def authenticate(self, access_token: str) -> CurrentAdmin:
        """The admin this access token signs in. Counts as activity."""
        if access_token.startswith(TokenPrefix.VISITOR_ACCESS.value):
            raise ForbiddenError  # a visitor session is never an admin session (SS-07)
        if not access_token.startswith(TokenPrefix.ADMIN_ACCESS.value):
            raise UnauthorizedError
        found = await self.repo.token_context(hash_token(access_token), "access")
        if found is None:
            raise UnauthorizedError
        token, session, admin = found
        now = self.clock.now()
        if token.expires_at <= now or not self._is_open(session, admin):
            raise _expired()
        session.last_seen_at = now
        return CurrentAdmin(admin, session)

    def _derived_pair(self, refresh_token: str) -> tuple[str, str]:
        key = self.settings.session_token_key
        return (
            derive_token(key, refresh_token, "access", TokenPrefix.ADMIN_ACCESS),
            derive_token(key, refresh_token, "refresh", TokenPrefix.ADMIN_REFRESH),
        )

    async def _replay_pair(self, token: AdminSessionToken, refresh_token: str) -> IssuedTokens:
        """The pair this refresh token already produced, recomputed (grace window)."""
        access, refresh = self._derived_pair(refresh_token)
        children = {child.kind: child for child in await self.repo.children_of(token.id)}
        access_row, refresh_row = children.get("access"), children.get("refresh")
        if (
            access_row is None
            or refresh_row is None
            or access_row.token_hash != hash_token(access)
            or refresh_row.token_hash != hash_token(refresh)
        ):
            raise _expired()
        return IssuedTokens(access, access_row.expires_at, refresh, refresh_row.expires_at)

    async def by_refresh_token(
        self, refresh_token: str
    ) -> tuple[AdminSessionToken, AdminSession, AdminUser]:
        """The token's row, locked, with its session and admin, whatever their state."""
        if not refresh_token.startswith(TokenPrefix.ADMIN_REFRESH.value):
            raise UnauthorizedError
        found = await self.repo.token_context(hash_token(refresh_token), "refresh", lock=True)
        if found is None:
            raise UnauthorizedError
        return found

    async def rotate(self, refresh_token: str) -> IssuedTokens:
        """Exchange a refresh token for a new pair."""
        token, session, admin = await self.by_refresh_token(refresh_token)
        now = self.clock.now()
        if not self._is_open(session, admin):
            raise _expired()
        if token.rotated_at is not None:
            if now - token.rotated_at <= REFRESH_GRACE:
                return await self._replay_pair(token, refresh_token)
            raise RefreshReusedError(session, admin)
        token.rotated_at = now
        access, refresh = self._derived_pair(refresh_token)
        return await self._store_pair(session, access, refresh, now, parent_id=token.id)


async def current_admin(request: Request, session: SessionDep) -> CurrentAdmin:
    """The signed-in superadmin, from `Authorization: Bearer hst_aa_...`."""
    token = bearer_token(request)
    service = AdminSessionService(
        AdminRepository(session), request.app.state.settings, request.app.state.services.clock
    )
    current = await service.authenticate(token)
    await session.commit()  # keeps the last-seen time
    return current


register_access(current_admin, Access.SUPERADMIN)

CurrentAdminDep = Annotated[CurrentAdmin, Depends(current_admin)]


async def recent_reauth(request: Request, current: CurrentAdminDep) -> CurrentAdmin:
    """The signed-in superadmin, who confirmed their password or a code just now (SA-08)."""
    until = current.session.reauth_until
    if until is None or until <= request.app.state.services.clock.now():
        raise ForbiddenError(code=ErrorCode.REAUTH_REQUIRED)
    return current


RecentReauthDep = Annotated[CurrentAdmin, Depends(recent_reauth)]
