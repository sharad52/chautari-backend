"""Bookings and payments as the superadmin sees them. Each public method is one
transaction."""

from collections.abc import Sequence
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import Clock
from app.core.content import check_version
from app.core.errors import ConflictError, ErrorCode, NotFoundError
from app.core.outbox import add_outbox_message
from app.modules.admins.contact import active_admin_ids
from app.modules.admins.editor import Editor
from app.modules.admins.service import actor_of
from app.modules.bookings.emails import BOOKING_DECIDED, REFUND_DECIDED
from app.modules.bookings.holds import StatusChanger, moves_of
from app.modules.bookings.models import Booking, Payment
from app.modules.bookings.repository import BookingRepository, Waiting
from app.modules.bookings.schemas import (
    AdminBookingFilters,
    AdminBookingOut,
    AdminPaymentFilters,
    AdminPaymentOut,
    BookingStatusChangeIn,
)
from app.modules.catalog.seats import SeatService


class AdminBookingService:
    def __init__(self, session: AsyncSession, clock: Clock) -> None:
        self.session = session
        self.clock = clock
        self.repo = BookingRepository(session)
        self.seats = SeatService(session, clock)
        self.statuses = StatusChanger(session, clock)

    async def list(self, filters: AdminBookingFilters) -> tuple[Sequence[AdminBookingOut], int]:
        found, total = await self.repo.admin_page(filters, self.clock.now())
        return await self._show_all(found), total

    async def waiting(self) -> Waiting:
        return await self.repo.waiting(self.clock.now())

    async def get(self, booking_id: UUID) -> AdminBookingOut:
        return await self._show(await self._booking(booking_id))

    async def change(
        self, editor: Editor, booking_id: UUID, body: BookingStatusChangeIn
    ) -> AdminBookingOut:
        found = await self._booking(booking_id)
        date = await self.seats.lock(found.departure_id)
        booking = await self.repo.booking(booking_id, lock=True)
        shown = await self._show(booking)
        check_version(booking, body.version, lambda: shown.model_dump(mode="json", by_alias=True))
        old = booking.status
        if body.to not in moves_of(old, "admin"):
            raise ConflictError
        if body.to == "confirmed" and date.status == "cancelled":
            raise ConflictError(code=ErrorCode.DEPARTURE_CANCELLED)
        if (old, body.to) == ("confirmed", "cancelled"):
            editor.require_reauth(self.clock.now())
        refused = (old, body.to) == ("cancellation_requested", "confirmed")
        booking.decision_reason = body.reason or None
        await self.statuses.change(date, booking, body.to, actor_of(editor.admin), editor.meta)
        if refused:  # only now: a booking with this status always has its request
            booking.cancel_reason = booking.cancel_requested_at = None
        await self._tell(booking, "refused" if refused else body.to)
        shown = await self._show(booking)
        await self.session.commit()
        return shown

    async def _tell(self, booking: Booking, decision: str) -> None:
        about = {"booking_id": str(booking.id)}
        said = {"decision": decision, "version": str(booking.version)}
        await add_outbox_message(self.session, BOOKING_DECIDED, about | said)
        if booking.paid_amount and decision in {"declined", "cancelled"}:
            # One message for each person, so a failing address does not stop the others.
            for admin_id in await active_admin_ids(self.session):
                who = {"admin_id": str(admin_id)}
                await add_outbox_message(self.session, REFUND_DECIDED, about | who)

    async def _booking(self, booking_id: UUID) -> Booking:
        found = await self.repo.find_booking(booking_id)
        if found is None:
            raise NotFoundError
        return found

    async def _show(self, booking: Booking) -> AdminBookingOut:
        return (await self._show_all([booking]))[0]

    async def _show_all(self, bookings: Sequence[Booking]) -> Sequence[AdminBookingOut]:
        await self.session.flush()
        payments = await self.repo.payments_by_booking(bookings)
        now = self.clock.now()
        return [self._out(booking, payments[booking.id], now) for booking in bookings]

    @staticmethod
    def _out(booking: Booking, payments: Sequence[Payment], now: datetime) -> AdminBookingOut:
        """An ended hold is shown as expired. Only the worker ends it: it asks the provider
        first, whether the money is there after all."""
        moves: dict[str, Any] = {"allowed_transitions": moves_of(booking.status, "admin")}
        if booking.hold_expires_at is not None and booking.hold_expires_at <= now:
            moves |= {"status": "expired", "hold_expires_at": None}
        return AdminBookingOut.of(booking, payments, now, **moves)


class AdminPaymentService:
    """Only reading: money moves at the provider."""

    def __init__(self, session: AsyncSession, clock: Clock) -> None:
        self.clock = clock
        self.repo = BookingRepository(session)

    async def list(self, filters: AdminPaymentFilters) -> tuple[Sequence[AdminPaymentOut], int]:
        found, total = await self.repo.payment_page(filters, self.clock.now())
        return [self._show(payment, number) for payment, number in found], total

    async def get(self, payment_id: UUID) -> AdminPaymentOut:
        found = await self.repo.payment_with_number(payment_id)
        if found is None:
            raise NotFoundError
        return self._show(*found)

    def _show(self, payment: Payment, booking_number: str) -> AdminPaymentOut:
        return AdminPaymentOut.of(
            payment,
            self.clock.now(),
            booking_id=payment.booking_id,
            booking_number=booking_number,
            provider=payment.provider,
            provider_reference=payment.provider_reference,
            created_at=payment.created_at,
        )
