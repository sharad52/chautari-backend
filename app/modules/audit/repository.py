"""Reads and writes audit entries. There is no update here, on purpose."""

from uuid import UUID

from sqlalchemy import ColumnElement, delete, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.audit.models import AuditLog
from app.modules.audit.schemas import AuditFilters

SEARCHED = (
    AuditLog.action,
    AuditLog.entity_type,
    AuditLog.entity_id,
    AuditLog.actor_label,
    AuditLog.request_id,
)


def _conditions(filters: AuditFilters) -> list[ColumnElement[bool]]:
    """`autoescape` makes % and _ in what the admin typed ordinary characters."""
    conditions: list[ColumnElement[bool]] = []
    if filters.actor_type is not None:
        conditions.append(AuditLog.actor_type == filters.actor_type)
    if filters.outcome is not None:
        conditions.append(AuditLog.outcome == filters.outcome)
    if filters.entity_type is not None:
        conditions.append(AuditLog.entity_type == filters.entity_type)
    if filters.action is not None:
        conditions.append(AuditLog.action.startswith(filters.action, autoescape=True))
    if filters.from_ is not None:
        conditions.append(AuditLog.at >= filters.from_)
    if filters.to is not None:
        conditions.append(AuditLog.at < filters.to)
    if filters.q is not None:
        matches = [column.icontains(filters.q, autoescape=True) for column in SEARCHED]
        conditions.append(or_(*matches))
    return conditions


class AuditRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def add(self, entry: AuditLog) -> None:
        self.session.add(entry)
        await self.session.flush()

    async def by_id(self, entry_id: UUID) -> AuditLog | None:
        return await self.session.get(AuditLog, entry_id)

    async def page(self, filters: AuditFilters) -> tuple[list[AuditLog], int]:
        """One page, newest first, and how many entries match in all."""
        conditions = _conditions(filters)
        total = await self.session.scalar(
            select(func.count()).select_from(AuditLog).where(*conditions)
        )
        if not total or filters.offset >= total:
            return [], total or 0
        rows = await self.session.scalars(
            select(AuditLog)
            .where(*conditions)
            .order_by(AuditLog.at.desc(), AuditLog.id.desc())
            .limit(filters.page_size)
            .offset(filters.offset)
        )
        return list(rows), total

    async def delete_expired(self, limit: int) -> int:
        """Delete up to `limit` entries older than one year. By the database's clock, as
        the trigger that guards the table does. Skips rows another run is deleting."""
        expired = (
            select(AuditLog.id)
            .where(AuditLog.at < func.now() - text("interval '1 year'"))
            .order_by(AuditLog.at)
            .limit(limit)
            .with_for_update(skip_locked=True)
        )
        rows = await self.session.scalars(
            delete(AuditLog)
            .where(AuditLog.id.in_(expired))
            .returning(AuditLog.id)
            .execution_options(synchronize_session=False)
        )
        return len(rows.all())
