"""What the visitor pages of the admin panel show about bookings."""

from collections.abc import Collection, Sequence
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.bookings.repository import BookingRepository


async def booking_counts(session: AsyncSession, visitor_ids: Collection[UUID]) -> dict[UUID, int]:
    """Bookings of every status. Visitors without one are not in it."""
    return await BookingRepository(session).counts_of(visitor_ids)


async def booking_numbers(session: AsyncSession, visitor_id: UUID) -> Sequence[str]:
    """The newest first."""
    return await BookingRepository(session).numbers_of(visitor_id)
