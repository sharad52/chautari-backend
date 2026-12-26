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
    await holds.release_of(visitor_id)
    for found in await repo.unpaid_of(visitor_id):
        date = await holds.seats.lock(found.departure_id)
        booking = await repo.booking(found.id, lock=True)
        actor = Actor("visitor", visitor_id, "Visitor")
        await holds.statuses.change(date, booking, "cancelled", actor)
    await session.flush()
    await repo.forget_never_paid(visitor_id, clock.now())
    await repo.delete_keys(visitor_id=visitor_id)
    await repo.delete_unused_quotes(visitor_id=visitor_id)
