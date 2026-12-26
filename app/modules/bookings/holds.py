"""Seats go back when the time to pay is over (BK-09).

The worker does this every minute. A request does it as well before it counts seats or
shows a booking, so a worker that is down never blocks a date. Nothing here commits.
"""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import Clock
from app.modules.audit.service import SYSTEM, Actor, AuditService, Change
from app.modules.bookings.models import BOOKED_STATUSES, HELD_STATUS, Booking
from app.modules.bookings.repository import BookingRepository
from app.modules.catalog.models import Departure
from app.modules.catalog.seats import SeatService, SeatState


def seat_state(status: str) -> SeatState:
    """How the seats of a booking with this status count."""
    if status == HELD_STATUS:
        return SeatState.HELD
    return SeatState.BOOKED if status in BOOKED_STATUSES else SeatState.NONE


class StatusChanger:
    """The only code that changes the status of a booking."""

    def __init__(self, session: AsyncSession, clock: Clock) -> None:
        self.clock = clock
        self.seats = SeatService(session, clock)
        self.audit = AuditService(session, clock)

    async def change(  # the locked date and booking, and who does what
        self, date: Departure, booking: Booking, status: str, actor: Actor, action: str
    ) -> None:
        old = booking.status
        await self.seats.move(date, booking.people, seat_state(old), seat_state(status))
        booking.status = status
        if status != HELD_STATUS:
            booking.hold_expires_at = None
        booking.updated_at = self.clock.now()
        booking.version += 1
        await self.audit.record(
            actor,
            f"booking.{action}",
            "success",
            meta=None,
            entity=("booking", str(booking.id)),
            changes=[Change("status", old, status)],
        )


class HoldService:
    def __init__(self, session: AsyncSession, clock: Clock) -> None:
        self.clock = clock
        self.repo = BookingRepository(session)
        self.seats = SeatService(session, clock)
        self.statuses = StatusChanger(session, clock)

    async def release(self, departure_id: UUID) -> None:
        """Expire the bookings of one date whose hold has ended."""
        now = self.clock.now()
        if not await self.repo.departures_with_ended_holds(now, departure_id=departure_id):
            return  # almost always, and then nothing gets locked
        date = await self.seats.lock(departure_id)
        for booking in await self.repo.lock_ended_holds(departure_id, now):
            await self.statuses.change(date, booking, "expired", SYSTEM, "expire")

    async def release_of(self, visitor_id: UUID) -> None:
        for departure_id in await self.repo.departures_with_ended_holds(
            self.clock.now(), visitor_id=visitor_id
        ):
            await self.release(departure_id)

    async def dates_to_release(self) -> Sequence[UUID]:
        return await self.repo.departures_with_ended_holds(self.clock.now())
