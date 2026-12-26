"""Queries for superadmins, their sessions, tokens, challenges and recovery codes. No
commits here: services own transactions. Lock order: admin, challenge, session."""

from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import delete, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ids import new_id
from app.modules.admins.models import (
    AdminMfaChallenge,
    AdminRecoveryCode,
    AdminSession,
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

    # Sessions

    async def revoke_sessions(self, admin_id: UUID, *, reason: str, now: datetime) -> None:
        await self.session.execute(
            update(AdminSession)
            .where(AdminSession.admin_id == admin_id, AdminSession.revoked_at.is_(None))
            .values(revoked_at=now, revoked_reason=reason)
        )

    # Second factor

    async def delete_challenges(self, admin_id: UUID) -> None:
        await self.session.execute(
            delete(AdminMfaChallenge).where(AdminMfaChallenge.admin_id == admin_id)
        )

    async def delete_recovery_codes(self, admin_id: UUID) -> None:
        await self.session.execute(
            delete(AdminRecoveryCode).where(AdminRecoveryCode.admin_id == admin_id)
        )
