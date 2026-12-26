"""Superadmin sessions (SS-01..SS-06, SS-11). Separate from visitor sessions: other
tables, other token prefixes, shorter lives. Only token hashes are stored.
"""

from datetime import datetime, timedelta
from uuid import UUID

from app.core.bff import RequestMeta
from app.core.clock import Clock
from app.core.config import Settings
from app.core.security import IssuedTokens, TokenPrefix, hash_token, ip_prefix, new_token
from app.modules.admins.models import AdminSession, AdminUser
from app.modules.admins.repository import AdminRepository

ACCESS_LIFETIME = timedelta(minutes=5)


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
