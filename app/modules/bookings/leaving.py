"""What happens to the bookings of a visitor who deletes their account."""

from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import Clock
from app.modules.audit.service import Actor
from app.modules.bookings.holds import HoldService
from app.modules.bookings.repository import BookingRepository


async def visitor_leaves(session: AsyncSession, clock: Clock, visitor_id: UUID) -> None:
    """In the transaction that deletes the account; the visitor is locked, so no new
    booking can appear. Paid bookings stay as they are: the trip goes on, and the accounts
    need them. The others end and lose every personal detail."""
    repo, holds = BookingRepository(session), HoldService(session, clock)
    # Date by date in one order, like everyone who locks more than one.
    for departure_id in await repo.held_dates_of(visitor_id):
        await holds.release(departure_id)
        date = await holds.seats.lock(departure_id)
        for booking in await repo.lock_unpaid(visitor_id, departure_id):
            actor = Actor("visitor", visitor_id, "Visitor")
            await holds.statuses.change(date, booking, "cancelled", actor)
    await session.flush()
    await repo.forget_never_paid(visitor_id, clock.now())
    await repo.delete_keys(visitor_id=visitor_id)
    await repo.delete_unused_quotes(visitor_id=visitor_id)
