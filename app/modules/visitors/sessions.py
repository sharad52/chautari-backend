"""Visitor sessions (SS-02, SS-03, SS-05, SS-08..SS-11).

A login creates a session (the token family) with a 15-minute access token and a
refresh token. Refreshing rotates both. The new pair is derived with HMAC from
the old refresh token and SESSION_TOKEN_KEY, so a retry inside the 30-second
grace window (two tabs refreshing at once) recomputes the same pair. Reuse after
that window means the old token was stolen or replayed: the whole family is
revoked.

Only token hashes are stored. Expiry is checked on every request against the
injected clock; the client's timers are a convenience.
"""

from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Annotated
from uuid import UUID

from fastapi import Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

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
from app.modules.visitors.models import Visitor, VisitorSession, VisitorSessionToken
from app.modules.visitors.repository import VisitorRepository

ACCESS_LIFETIME = timedelta(minutes=15)
REFRESH_GRACE = timedelta(seconds=30)
LAST_SEEN_RESOLUTION = timedelta(minutes=1)


@dataclass(frozen=True)
class CurrentVisitor:
    visitor: Visitor
    session_id: UUID


def _expired() -> UnauthorizedError:
    return UnauthorizedError(code=ErrorCode.SESSION_EXPIRED)


def is_active(visitor: Visitor | None) -> bool:
    return visitor is not None and visitor.status == "active" and visitor.deleted_at is None


class SessionService:
    """Session rules. Callers commit, except when reuse revokes a family (see `rotate`)."""

    def __init__(self, repo: VisitorRepository, settings: Settings, clock: Clock) -> None:
        self.repo = repo
        self.settings = settings
        self.clock = clock

    def _refresh_expiry(self, now: datetime, session: VisitorSession) -> datetime:
        sliding = now + timedelta(days=self.settings.visitor_session_days)
        return min(sliding, session.absolute_expires_at)

    async def _store_pair(
        self,
        session: VisitorSession,
        access: str,
        refresh: str,
        now: datetime,
        parent_id: UUID | None = None,
    ) -> IssuedTokens:
        access_expires = min(now + ACCESS_LIFETIME, session.absolute_expires_at)
        refresh_expires = self._refresh_expiry(now, session)
        await self.repo.add_token(
            session_id=session.id,
            kind="access",
            token_hash=hash_token(access),
            expires_at=access_expires,
            now=now,
            parent_id=parent_id,
        )
        await self.repo.add_token(
            session_id=session.id,
            kind="refresh",
            token_hash=hash_token(refresh),
            expires_at=refresh_expires,
            now=now,
            parent_id=parent_id,
        )
        return IssuedTokens(access, access_expires, refresh, refresh_expires)

    async def create(
        self, visitor: Visitor, meta: RequestMeta
    ) -> tuple[VisitorSession, IssuedTokens]:
        now = self.clock.now()
        session = await self.repo.add_session(
            visitor_id=visitor.id,
            now=now,
            absolute_expires_at=now + timedelta(days=self.settings.visitor_session_absolute_days),
            user_agent=meta.user_agent,
            ip_prefix=ip_prefix(meta.client_ip),
        )
        tokens = await self._store_pair(
            session,
            new_token(TokenPrefix.VISITOR_ACCESS),
            new_token(TokenPrefix.VISITOR_REFRESH),
            now,
        )
        return session, tokens

    async def authenticate(self, access_token: str) -> CurrentVisitor:
        if access_token.startswith(TokenPrefix.ADMIN_ACCESS.value):
            raise ForbiddenError  # an admin session is never a visitor session (SS-08)
        if not access_token.startswith(TokenPrefix.VISITOR_ACCESS.value):
            raise UnauthorizedError
        found = await self.repo.access_context(hash_token(access_token))
        if found is None:
            raise UnauthorizedError
        token, session, visitor = found
        now = self.clock.now()
        if (
            token.expires_at <= now
            or session.revoked_at is not None
            or session.absolute_expires_at <= now
            or not is_active(visitor)
        ):
            raise _expired()
        if now - session.last_seen_at >= LAST_SEEN_RESOLUTION:
            session.last_seen_at = now
        return CurrentVisitor(visitor=visitor, session_id=session.id)

    def _derived_pair(self, refresh_token: str) -> tuple[str, str]:
        key = self.settings.session_token_key
        return (
            derive_token(key, refresh_token, "access", TokenPrefix.VISITOR_ACCESS),
            derive_token(key, refresh_token, "refresh", TokenPrefix.VISITOR_REFRESH),
        )

    async def _replay_pair(self, token: VisitorSessionToken, refresh_token: str) -> IssuedTokens:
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

    async def rotate(self, refresh_token: str) -> IssuedTokens:
        """Exchange a refresh token for a new pair.

        Reuse outside the grace window revokes the family and commits that at once,
        so the revocation survives the error response.
        """
        if not refresh_token.startswith(TokenPrefix.VISITOR_REFRESH.value):
            raise UnauthorizedError
        token = await self.repo.token_for_update(hash_token(refresh_token), "refresh")
        if token is None:
            raise UnauthorizedError
        session = await self.repo.session_by_id(token.session_id)
        now = self.clock.now()
        if session is None or session.revoked_at is not None or session.absolute_expires_at <= now:
            raise _expired()
        if token.rotated_at is not None:
            if now - token.rotated_at <= REFRESH_GRACE:
                return await self._replay_pair(token, refresh_token)
            await self.repo.revoke_session(session.id, reason="refresh_reuse", now=now)
            await self.repo.session.commit()
            raise _expired()
        if token.expires_at <= now or not is_active(await self.repo.by_id(session.visitor_id)):
            raise _expired()
        token.rotated_at = now
        session.last_seen_at = now
        access, refresh = self._derived_pair(refresh_token)
        return await self._store_pair(session, access, refresh, now, parent_id=token.id)

    async def revoke(self, session_id: UUID, reason: str) -> None:
        await self.repo.revoke_session(session_id, reason=reason, now=self.clock.now())

    async def revoke_all(self, visitor_id: UUID, reason: str, *, keep: UUID | None = None) -> None:
        await self.repo.revoke_sessions(
            visitor_id, reason=reason, now=self.clock.now(), except_session=keep
        )


async def current_visitor(request: Request, session: SessionDep) -> CurrentVisitor:
    """The signed-in visitor, from `Authorization: Bearer hst_va_...`."""
    token = bearer_token(request)
    service = SessionService(
        VisitorRepository(session), request.app.state.settings, request.app.state.services.clock
    )
    current = await service.authenticate(token)
    await session.commit()  # keeps the last-seen time
    return current


register_access(current_visitor, Access.VISITOR)

CurrentVisitorDep = Annotated[CurrentVisitor, Depends(current_visitor)]


async def lock_active_visitor(session: AsyncSession, visitor_id: UUID) -> None:
    """Keep the account as it is until the transaction ends. 401 if it was disabled or
    deleted since the request was let in."""
    if not is_active(await VisitorRepository(session).by_id(visitor_id, for_update=True)):
        raise _expired()
