"""Visitors as the superadmin sees them. Each public method is one transaction. An account
that was deleted is not there any more, for the admin either."""

from collections.abc import Sequence
from typing import Literal
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import Clock
from app.core.config import Settings
from app.core.errors import NotFoundError
from app.modules.admins.editor import Editor
from app.modules.audit.service import AuditService, Change
from app.modules.bookings.history import booking_counts, booking_numbers
from app.modules.visitors.models import Visitor
from app.modules.visitors.repository import VisitorRepository
from app.modules.visitors.schemas import AdminVisitorDetailOut, AdminVisitorOut, VisitorFilters
from app.modules.visitors.sessions import SessionService

VisitorAction = Literal["disable", "enable"]


class AdminVisitorService:
    def __init__(self, session: AsyncSession, settings: Settings, clock: Clock) -> None:
        self.session = session
        self.clock = clock
        self.repo = VisitorRepository(session)
        self.sessions = SessionService(self.repo, settings, clock)
        self.audit = AuditService(session, clock)

    async def list(self, filters: VisitorFilters) -> tuple[Sequence[AdminVisitorOut], int]:
        found, total = await self.repo.page(filters)
        counts = await booking_counts(self.session, [visitor.id for visitor in found])
        return [AdminVisitorOut.of(visitor, counts.get(visitor.id, 0)) for visitor in found], total

    async def get(self, visitor_id: UUID) -> AdminVisitorDetailOut:
        visitor = await self._visitor(visitor_id)
        numbers = await booking_numbers(self.session, visitor_id)
        return AdminVisitorDetailOut.of(
            visitor, len(numbers), phone=visitor.phone, booking_numbers=numbers
        )

    async def set_status(
        self, editor: Editor, visitor_id: UUID, action: VisitorAction
    ) -> AdminVisitorOut:
        """Paid bookings go on, and unpaid ones run out."""
        # The lock is the one signing in and booking wait for.
        visitor = await self._visitor(visitor_id, for_update=True)
        now = self.clock.now()
        if action == "disable":
            editor.require_reauth(now)
        old, new = visitor.status, "disabled" if action == "disable" else "active"
        if old != new:
            visitor.status, visitor.updated_at = new, now
            if new == "disabled":
                await self.sessions.revoke_all(visitor_id, "disabled")
            await editor.record(
                self.audit, action, ("visitor", visitor_id), [Change("status", old, new)]
            )
        counts = await booking_counts(self.session, [visitor_id])
        shown = AdminVisitorOut.of(visitor, counts.get(visitor_id, 0))
        await self.session.commit()
        return shown

    async def _visitor(self, visitor_id: UUID, *, for_update: bool = False) -> Visitor:
        visitor = await self.repo.by_id(visitor_id, for_update=for_update)
        if visitor is None or visitor.deleted_at is not None:
            raise NotFoundError
        return visitor
