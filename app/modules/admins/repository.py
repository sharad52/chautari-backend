"""Queries for superadmins, their sessions, tokens, challenges and recovery codes. No
commits here: services own transactions. Lock order: admin, challenge, session."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import delete, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ids import new_id
from app.modules.admins.models import (
    AdminMfaChallenge,
    AdminRecoveryCode,
    AdminSession,
    AdminSessionToken,
    AdminUser,
)


class AdminRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    # Accounts

    async def insert_if_absent(self, **fields: Any) -> UUID | None:
        """Insert an admin unless the email exists. None when it does."""
        statement = (
            insert(AdminUser)
            .values(id=new_id(), **fields)
            .on_conflict_do_nothing(index_elements=[AdminUser.email])
            .returning(AdminUser.id)
        )
        result: UUID | None = await self.session.scalar(statement)
        return result

    async def by_email(self, email: str, *, for_update: bool = False) -> AdminUser | None:
        statement = select(AdminUser).where(AdminUser.email == email)
        if for_update:
            statement = statement.with_for_update().execution_options(populate_existing=True)
        return await self.session.scalar(statement)

    async def by_id(self, admin_id: UUID, *, for_update: bool = False) -> AdminUser | None:
        """With `for_update`, locks the row and re-reads it, even if it was loaded before."""
        statement = select(AdminUser).where(AdminUser.id == admin_id)
        if for_update:
            statement = statement.with_for_update().execution_options(populate_existing=True)
        return await self.session.scalar(statement)

    async def active_ids(self) -> list[UUID]:
        rows = await self.session.scalars(
            select(AdminUser.id).where(AdminUser.status == "active").order_by(AdminUser.id)
        )
        return list(rows)

    async def lock_active(self) -> list[AdminUser]:
        """Every active admin, locked in one order, so two commands cannot each disable
        "the other one"."""
        rows = await self.session.scalars(
            select(AdminUser)
            .where(AdminUser.status == "active")
            .order_by(AdminUser.id)
            .with_for_update()
        )
        return list(rows)

    # Sessions and their tokens

    async def add_session(
        self,
        *,
        admin_id: UUID,
        now: datetime,
        absolute_expires_at: datetime,
        user_agent: str | None,
        ip_prefix: str,
    ) -> AdminSession:
        session = AdminSession(
            id=new_id(),
            admin_id=admin_id,
            created_at=now,
            last_seen_at=now,
            absolute_expires_at=absolute_expires_at,
            user_agent=user_agent,
            ip_prefix=ip_prefix,
        )
        self.session.add(session)
        await self.session.flush()
        return session

    async def add_token(  # noqa: PLR0913  # one keyword per column
        self,
        *,
        session_id: UUID,
        kind: str,
        token_hash: bytes,
        expires_at: datetime,
        now: datetime,
        parent_id: UUID | None = None,
    ) -> None:
        self.session.add(
            AdminSessionToken(
                id=new_id(),
                session_id=session_id,
                kind=kind,
                token_hash=token_hash,
                expires_at=expires_at,
                created_at=now,
                parent_id=parent_id,
            )
        )
        await self.session.flush()

    async def token_context(
        self, token_hash: bytes, kind: str, *, lock: bool = False
    ) -> tuple[AdminSessionToken, AdminSession, AdminUser] | None:
        """A token with its session and admin. `lock` locks the token's row only."""
        statement = (
            select(AdminSessionToken, AdminSession, AdminUser)
            .join(AdminSession, AdminSession.id == AdminSessionToken.session_id)
            .join(AdminUser, AdminUser.id == AdminSession.admin_id)
            .where(AdminSessionToken.token_hash == token_hash, AdminSessionToken.kind == kind)
        )
        if lock:
            statement = statement.with_for_update(of=AdminSessionToken)
        row = (await self.session.execute(statement)).one_or_none()
        if row is None:
            return None
        token, session, admin = row
        return token, session, admin

    async def children_of(self, token_id: UUID) -> list[AdminSessionToken]:
        rows = await self.session.scalars(
            select(AdminSessionToken).where(AdminSessionToken.parent_id == token_id)
        )
        return list(rows)

    async def revoke_session(self, session_id: UUID, *, reason: str, now: datetime) -> bool:
        """False if it had already ended."""
        revoked = await self.session.scalar(
            update(AdminSession)
            .where(AdminSession.id == session_id, AdminSession.revoked_at.is_(None))
            .values(revoked_at=now, revoked_reason=reason)
            .returning(AdminSession.id)
        )
        return revoked is not None

    async def open_sessions(
        self, admin_id: UUID, *, now: datetime, idle_since: datetime
    ) -> list[AdminSession]:
        """Those that still sign the admin in, the last used first. Nothing marks a session
        that ran out: only its times tell."""
        rows = await self.session.scalars(
            select(AdminSession)
            .where(
                AdminSession.admin_id == admin_id,
                AdminSession.revoked_at.is_(None),
                AdminSession.last_seen_at > idle_since,
                AdminSession.absolute_expires_at > now,
            )
            .order_by(AdminSession.last_seen_at.desc(), AdminSession.id.desc())
        )
        return list(rows)

    async def lock_session(self, session_id: UUID) -> AdminSession | None:
        """Lock the session and re-read it, even if it was loaded before."""
        return await self.session.scalar(
            select(AdminSession)
            .where(AdminSession.id == session_id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )

    async def is_new_device(self, session: AdminSession) -> bool:
        """True if the admin signed in before, but never with this browser and network."""
        earlier = select(AdminSession.id).where(
            AdminSession.admin_id == session.admin_id, AdminSession.id != session.id
        )
        same = earlier.where(
            AdminSession.user_agent.is_not_distinct_from(session.user_agent),
            AdminSession.ip_prefix == session.ip_prefix,
        )
        return bool(await self.session.scalar(select(earlier.exists() & ~same.exists())))

    async def revoke_sessions(
        self, admin_id: UUID, *, reason: str, now: datetime, keep: UUID | None = None
    ) -> None:
        statement = (
            update(AdminSession)
            .where(AdminSession.admin_id == admin_id, AdminSession.revoked_at.is_(None))
            .values(revoked_at=now, revoked_reason=reason)
        )
        if keep is not None:
            statement = statement.where(AdminSession.id != keep)
        await self.session.execute(statement)

    # Second factor

    async def add_challenge(
        self, *, admin_id: UUID, token_hash: bytes, now: datetime, expires_at: datetime
    ) -> AdminMfaChallenge:
        challenge = AdminMfaChallenge(
            id=new_id(),
            admin_id=admin_id,
            token_hash=token_hash,
            created_at=now,
            expires_at=expires_at,
        )
        self.session.add(challenge)
        await self.session.flush()
        return challenge

    async def challenge(
        self, token_hash: bytes, *, for_update: bool = False
    ) -> AdminMfaChallenge | None:
        statement = select(AdminMfaChallenge).where(AdminMfaChallenge.token_hash == token_hash)
        if for_update:
            statement = statement.with_for_update().execution_options(populate_existing=True)
        return await self.session.scalar(statement)

    async def delete_challenges(
        self, admin_id: UUID, *, expired_at: datetime | None = None
    ) -> None:
        """All of the admin's challenges, or only those expired at the given time."""
        statement = delete(AdminMfaChallenge).where(AdminMfaChallenge.admin_id == admin_id)
        if expired_at is not None:
            statement = statement.where(AdminMfaChallenge.expires_at <= expired_at)
        await self.session.execute(statement)

    async def add_recovery_codes(
        self, admin_id: UUID, code_hashes: list[bytes], now: datetime
    ) -> None:
        self.session.add_all(
            AdminRecoveryCode(id=new_id(), admin_id=admin_id, code_hash=code_hash, created_at=now)
            for code_hash in code_hashes
        )
        await self.session.flush()

    async def count_recovery_codes(self, admin_id: UUID) -> int:
        count = await self.session.scalar(
            select(func.count())
            .select_from(AdminRecoveryCode)
            .where(AdminRecoveryCode.admin_id == admin_id)
        )
        return count or 0

    async def use_recovery_code(self, admin_id: UUID, code_hash: bytes) -> bool:
        """Delete the code. False if the admin has no such code."""
        deleted = await self.session.scalar(
            delete(AdminRecoveryCode)
            .where(AdminRecoveryCode.admin_id == admin_id, AdminRecoveryCode.code_hash == code_hash)
            .returning(AdminRecoveryCode.id)
        )
        return deleted is not None

    async def delete_recovery_codes(self, admin_id: UUID) -> None:
        await self.session.execute(
            delete(AdminRecoveryCode).where(AdminRecoveryCode.admin_id == admin_id)
        )
