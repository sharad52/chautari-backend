"""Queries for visitors, their sessions and tokens. No commits here: services own
transactions."""

from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import ColumnElement, delete, exists, func, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ids import new_id
from app.core.pagination import has_words, ordering
from app.modules.visitors.models import (
    Visitor,
    VisitorActionToken,
    VisitorSession,
    VisitorSessionToken,
)
from app.modules.visitors.schemas import VisitorFilters

_SORTS = {
    "createdAt": (Visitor.created_at, Visitor.id),
    "fullName": (func.lower(Visitor.full_name), Visitor.id),
}


class VisitorRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    # Visitors

    async def insert_if_absent(self, **fields: Any) -> UUID | None:
        """Insert a visitor unless the email exists. None when it does."""
        statement = (
            insert(Visitor)
            .values({"id": new_id(), **fields})
            .on_conflict_do_nothing(index_elements=[Visitor.email])
            .returning(Visitor.id)
        )
        result: UUID | None = await self.session.scalar(statement)
        return result

    async def by_email(self, email: str, *, for_update: bool = False) -> Visitor | None:
        statement = select(Visitor).where(Visitor.email == email)
        if for_update:
            statement = statement.with_for_update().execution_options(populate_existing=True)
        return await self.session.scalar(statement)

    async def by_id(self, visitor_id: UUID, *, for_update: bool = False) -> Visitor | None:
        """With `for_update`, locks the row and re-reads it, even if it was loaded before."""
        statement = select(Visitor).where(Visitor.id == visitor_id)
        if for_update:
            statement = statement.with_for_update().execution_options(populate_existing=True)
        return await self.session.scalar(statement)

    async def page(self, filters: VisitorFilters) -> tuple[Sequence[Visitor], int]:
        """Without the accounts that were deleted."""
        wanted: list[ColumnElement[bool]] = [Visitor.deleted_at.is_(None)]
        if filters.q is not None:
            wanted.append(has_words(filters.q, Visitor.full_name, Visitor.email))
        if filters.status is not None:
            wanted.append(Visitor.status == filters.status)
        count = select(func.count()).select_from(Visitor).where(*wanted)
        total = await self.session.scalar(count) or 0
        query = select(Visitor).where(*wanted).order_by(*ordering(filters.sort, _SORTS))
        rows = await self.session.scalars(query.offset(filters.offset).limit(filters.page_size))
        return rows.all(), total

    async def anonymise(self, visitor_id: UUID, now: datetime) -> None:
        """Remove the personal details and keep the row, which bookings refer to. The
        email is freed, so the person can sign up again."""
        await self.session.execute(
            delete(VisitorActionToken).where(VisitorActionToken.visitor_id == visitor_id)
        )
        await self.session.execute(
            update(Visitor)
            .where(Visitor.id == visitor_id)
            .values(
                email=f"deleted-{visitor_id}@deleted.invalid",
                full_name="Deleted visitor",
                phone=None,
                password_hash=None,
                status="disabled",
                deleted_at=now,
                updated_at=now,
            )
        )

    # Sessions and their tokens

    async def add_session(
        self,
        *,
        visitor_id: UUID,
        now: datetime,
        absolute_expires_at: datetime,
        user_agent: str | None,
        ip_prefix: str,
    ) -> VisitorSession:
        session = VisitorSession(
            id=new_id(),
            visitor_id=visitor_id,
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
    ) -> VisitorSessionToken:
        token = VisitorSessionToken(
            id=new_id(),
            session_id=session_id,
            kind=kind,
            token_hash=token_hash,
            expires_at=expires_at,
            created_at=now,
            parent_id=parent_id,
        )
        self.session.add(token)
        await self.session.flush()
        return token

    async def token_for_update(self, token_hash: bytes, kind: str) -> VisitorSessionToken | None:
        return await self.session.scalar(
            select(VisitorSessionToken)
            .where(VisitorSessionToken.token_hash == token_hash, VisitorSessionToken.kind == kind)
            .with_for_update()
        )

    async def session_by_id(self, session_id: UUID) -> VisitorSession | None:
        return await self.session.get(VisitorSession, session_id)

    async def access_context(
        self, token_hash: bytes
    ) -> tuple[VisitorSessionToken, VisitorSession, Visitor] | None:
        row = (
            await self.session.execute(
                select(VisitorSessionToken, VisitorSession, Visitor)
                .join(VisitorSession, VisitorSession.id == VisitorSessionToken.session_id)
                .join(Visitor, Visitor.id == VisitorSession.visitor_id)
                .where(
                    VisitorSessionToken.token_hash == token_hash,
                    VisitorSessionToken.kind == "access",
                )
            )
        ).one_or_none()
        if row is None:
            return None
        token, session, visitor = row
        return token, session, visitor

    async def children_of(self, token_id: UUID) -> list[VisitorSessionToken]:
        rows = await self.session.scalars(
            select(VisitorSessionToken).where(VisitorSessionToken.parent_id == token_id)
        )
        return list(rows)

    async def revoke_session(self, session_id: UUID, *, reason: str, now: datetime) -> None:
        await self.session.execute(
            update(VisitorSession)
            .where(VisitorSession.id == session_id, VisitorSession.revoked_at.is_(None))
            .values(revoked_at=now, revoked_reason=reason)
        )

    async def revoke_sessions(
        self,
        visitor_id: UUID,
        *,
        reason: str,
        now: datetime,
        except_session: UUID | None = None,
    ) -> int:
        statement = (
            update(VisitorSession)
            .where(VisitorSession.visitor_id == visitor_id, VisitorSession.revoked_at.is_(None))
            .values(revoked_at=now, revoked_reason=reason)
        )
        if except_session is not None:
            statement = statement.where(VisitorSession.id != except_session)
        result = await self.session.execute(statement)
        return int(result.rowcount)  # type: ignore[attr-defined]

    async def has_earlier_sessions(self, visitor_id: UUID, *, exclude: UUID) -> bool:
        found = await self.session.scalar(
            select(
                exists().where(
                    VisitorSession.visitor_id == visitor_id, VisitorSession.id != exclude
                )
            )
        )
        return bool(found)

    async def has_seen_device(
        self, visitor_id: UUID, user_agent: str | None, ip_prefix: str, *, exclude: UUID
    ) -> bool:
        found = await self.session.scalar(
            select(
                exists().where(
                    VisitorSession.visitor_id == visitor_id,
                    VisitorSession.id != exclude,
                    VisitorSession.user_agent.is_not_distinct_from(user_agent),
                    VisitorSession.ip_prefix == ip_prefix,
                )
            )
        )
        return bool(found)

    # Email verification and password reset tokens

    async def supersede_action_tokens(self, visitor_id: UUID, purpose: str, now: datetime) -> None:
        await self.session.execute(
            update(VisitorActionToken)
            .where(
                VisitorActionToken.visitor_id == visitor_id,
                VisitorActionToken.purpose == purpose,
                VisitorActionToken.used_at.is_(None),
                VisitorActionToken.superseded_at.is_(None),
            )
            .values(superseded_at=now)
        )

    async def add_action_token(
        self,
        *,
        visitor_id: UUID,
        purpose: str,
        token_hash: bytes,
        expires_at: datetime,
        now: datetime,
    ) -> VisitorActionToken:
        token = VisitorActionToken(
            id=new_id(),
            visitor_id=visitor_id,
            purpose=purpose,
            token_hash=token_hash,
            expires_at=expires_at,
            created_at=now,
        )
        self.session.add(token)
        await self.session.flush()
        return token

    async def action_token(
        self, token_hash: bytes, purpose: str, *, for_update: bool = False
    ) -> VisitorActionToken | None:
        statement = select(VisitorActionToken).where(
            VisitorActionToken.token_hash == token_hash,
            VisitorActionToken.purpose == purpose,
        )
        if for_update:
            statement = statement.with_for_update().execution_options(populate_existing=True)
        return await self.session.scalar(statement)
