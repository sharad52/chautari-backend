"""Status changes (BK-06), and seats that go back when the time to pay is over (BK-09).

The worker does this every minute. A request does it as well before it counts seats or
shows a booking, so a worker that is down never blocks a date. Nothing here commits.
"""

from collections.abc import Sequence
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.bff import RequestMeta
from app.core.clock import Clock
from app.core.errors import ConflictError
from app.modules.audit.service import SYSTEM, Actor, AuditService, Change
from app.modules.bookings.models import BOOKED_STATUSES, HELD_STATUS, Booking
from app.modules.bookings.refresh import refresh_pages_of
from app.modules.bookings.repository import BookingRepository
from app.modules.catalog.models import Departure
from app.modules.catalog.seats import SeatService, SeatState

# Who may move a booking from one status to another. Nothing else is possible.
_MOVES = {
    ("pending_payment", "pending_confirmation"): "system",
    ("pending_payment", "expired"): "system",
    ("pending_payment", "cancelled"): "visitor",
    ("pending_confirmation", "confirmed"): "admin",
    ("pending_confirmation", "declined"): "admin",
    ("confirmed", "cancellation_requested"): "visitor",
    ("confirmed", "cancelled"): "admin",
    ("cancellation_requested", "cancelled"): "admin",
    ("cancellation_requested", "confirmed"): "admin",
}
# The names of the moves in the audit log.
_ACTIONS = {
    "pending_confirmation": "booking.pay",
    "expired": "booking.expire",
    "cancelled": "booking.cancel",
    "confirmed": "booking.confirm",
    "declined": "booking.decline",
    "cancellation_requested": "booking.request_cancellation",
}


# Statuses in which nobody is to pay any more, and what the open checkout then says.
_ENDS_CHECKOUTS = {"expired": "expired", "cancelled": "booking_cancelled"}


def moves_of(status: str, actor_type: str) -> list[str]:
    """Where this kind of user may move a booking with this status."""
    return [new for (old, new), who in _MOVES.items() if (old, who) == (status, actor_type)]


def seat_state(status: str) -> SeatState:
    """How the seats of a booking with this status count."""
    if status == HELD_STATUS:
        return SeatState.HELD
    return SeatState.BOOKED if status in BOOKED_STATUSES else SeatState.NONE


class StatusChanger:
    """The only code that changes the status of a booking."""

    def __init__(self, session: AsyncSession, clock: Clock) -> None:
        self.session = session
        self.clock = clock
        self.repo = BookingRepository(session)
        self.seats = SeatService(session, clock)
        self.audit = AuditService(session, clock)

    async def move_seats(
        self, date: Departure, people: int, old: SeatState, new: SeatState
    ) -> None:
        """The date is locked."""
        await self.seats.move(date, people, old, new)
        if SeatState.NONE in {old, new}:  # otherwise as many are left as before
            await refresh_pages_of(self.session, date.id)

    async def change(
        self,
        date: Departure,
        booking: Booking,
        status: str,
        actor: Actor,
        meta: RequestMeta | None = None,
    ) -> None:
        """The date and the booking are locked. 409 for a move that is not in the table."""
        old = booking.status
        if _MOVES.get((old, status)) != actor.type:
            raise ConflictError
        await self.move_seats(date, booking.people, seat_state(old), seat_state(status))
        booking.status = status
        if status != HELD_STATUS:
            booking.hold_expires_at = None
        if status in _ENDS_CHECKOUTS:
            reason = _ENDS_CHECKOUTS[status]
            await self.repo.end_checkouts(booking.id, reason, self.clock.now())
        booking.updated_at = self.clock.now()
        booking.version += 1
        await self.audit.record(
            actor,
            _ACTIONS[status],
            "success",
            meta=meta,
            entity=("booking", str(booking.id)),
            changes=[Change("status", old, status)],
        )


class HoldService:
    def __init__(self, session: AsyncSession, clock: Clock) -> None:
        self.clock = clock
        self.repo = BookingRepository(session)
        self.seats = SeatService(session, clock)
        self.statuses = StatusChanger(session, clock)

    async def release(self, departure_id: UUID) -> int:
        """Expire the bookings of one date whose hold has ended. How many there were."""
        now = self.clock.now()
        if not await self.repo.departures_with_ended_holds(now, departure_id=departure_id):
            return 0  # almost always, and then nothing gets locked
        date = await self.seats.lock(departure_id)
        ended = await self.repo.lock_ended_holds(departure_id, now)
        for booking in ended:
            await self.statuses.change(date, booking, "expired", SYSTEM)
        return len(ended)

    async def release_of(self, visitor_id: UUID) -> None:
        for departure_id in await self.repo.departures_with_ended_holds(
            self.clock.now(), visitor_id=visitor_id
        ):
            await self.release(departure_id)

    async def dates_to_release(self) -> Sequence[UUID]:
        return await self.repo.departures_with_ended_holds(self.clock.now())

    async def ended_seats(self) -> dict[UUID, int]:
        """Seats by date that are free again, although nothing has written that down yet.
        For readers that must not change anything. Nearly always empty."""
        return await self.repo.ended_seats(self.clock.now())
