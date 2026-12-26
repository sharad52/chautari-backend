"""Bookings as the superadmin sees them. Each public method is one transaction, except
that ended holds are let go first, one date at a time."""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import Clock
from app.core.errors import NotFoundError
from app.modules.bookings.holds import HoldService, moves_of
from app.modules.bookings.models import Booking
from app.modules.bookings.repository import BookingRepository
from app.modules.bookings.schemas import AdminBookingFilters, AdminBookingOut


class AdminBookingService:
    def __init__(self, session: AsyncSession, clock: Clock) -> None:
        self.session = session
        self.clock = clock
        self.repo = BookingRepository(session)
        self.holds = HoldService(session, clock)

    async def list(self, filters: AdminBookingFilters) -> tuple[Sequence[AdminBookingOut], int]:
        for departure_id in await self.holds.dates_to_release():
            await self.holds.release(departure_id)
            await self.session.commit()  # no visitor waits for the other dates
        found, total = await self.repo.admin_page(filters)
        return await self._show_all(found), total

    async def get(self, booking_id: UUID) -> AdminBookingOut:
        booking = await self._booking(booking_id)
        if await self.holds.release(booking.departure_id):
            await self.session.commit()
            booking = await self.repo.booking(booking_id)
        return (await self._show_all([booking]))[0]

    async def _booking(self, booking_id: UUID) -> Booking:
        found = await self.repo.find_booking(booking_id)
        if found is None:
            raise NotFoundError
        return found

    async def _show_all(self, bookings: Sequence[Booking]) -> Sequence[AdminBookingOut]:
        payments = await self.repo.payments_by_booking(bookings)
        now = self.clock.now()
        return [
            AdminBookingOut.of(
                booking,
                payments[booking.id],
                now,
                allowed_transitions=moves_of(booking.status, "admin"),
            )
            for booking in bookings
        ]
