"""A visitor's bookings. Each public method is one transaction.

Locks are always taken in this order: visitor, departure, booking, payment.
"""

import math
from collections.abc import Sequence
from datetime import timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.bff import RequestMeta
from app.core.clock import Clock
from app.core.errors import ConflictError, ErrorCode, NotFoundError, RateLimitedError
from app.core.ids import new_id
from app.core.ratelimit import RateLimiter
from app.modules.audit.service import Actor
from app.modules.bookings import numbers
from app.modules.bookings.holds import HoldService, StatusChanger
from app.modules.bookings.idempotency import claim
from app.modules.bookings.limits import BOOKINGS
from app.modules.bookings.models import HELD_STATUS, Booking, Payment, Quote
from app.modules.bookings.repository import BookingRepository
from app.modules.bookings.schemas import (
    BookingFilters,
    BookingIn,
    BookingOut,
    CancellationRequestIn,
)
from app.modules.catalog.seats import SeatService, SeatState
from app.modules.visitors.sessions import lock_active_visitor

# Seats stay held this long after the quote has expired: the time to pay.
TIME_TO_PAY = timedelta(minutes=15)
MAX_UNPAID = 3


class BookingService:
    def __init__(self, session: AsyncSession, clock: Clock, limiter: RateLimiter) -> None:
        self.session = session
        self.clock = clock
        self.limiter = limiter
        self.repo = BookingRepository(session)
        self.seats = SeatService(session, clock)
        self.holds = HoldService(session, clock)
        self.statuses = StatusChanger(session, clock)

    async def create(self, visitor_id: UUID, body: BookingIn, key: UUID) -> BookingOut:
        await self.limiter.hit(BOOKINGS, str(visitor_id))
        # One booking of a visitor at a time, and none for an account being deleted.
        await lock_active_visitor(self.session, visitor_id)
        booking_id = new_id()
        first = await claim(
            self.repo,
            self.clock,
            owner=(visitor_id, "booking"),
            key=key,
            body=body,
            result_id=booking_id,
        )
        if first is not None:
            await self.holds.release_of(visitor_id)
            shown = await self._show(await self.repo.booking(first))
            await self.session.commit()
            return shown
        quote = await self._valid_quote(visitor_id, body.quote_id)
        await self._check_unpaid(visitor_id)
        booking = await self._book(booking_id, quote, body)
        shown = await self._show(booking)
        await self.session.commit()
        return shown

    async def _show_all(self, bookings: Sequence[Booking]) -> list[BookingOut]:
        await self.session.flush()
        payments: dict[UUID, list[Payment]] = {booking.id: [] for booking in bookings}
        for payment in await self.repo.payments_of(list(payments)):
            payments[payment.booking_id].append(payment)
        now = self.clock.now()
        return [BookingOut.of(booking, payments[booking.id], now) for booking in bookings]

    async def _show(self, booking: Booking) -> BookingOut:
        return (await self._show_all([booking]))[0]

    async def _valid_quote(self, visitor_id: UUID, quote_id: UUID) -> Quote:
        quote = await self.repo.quote_of(visitor_id, quote_id)
        if quote is None:
            raise NotFoundError
        if quote.expires_at <= self.clock.now() or await self.repo.quote_is_used(quote.id):
            raise ConflictError(code=ErrorCode.QUOTE_EXPIRED)
        return quote

    async def _check_unpaid(self, visitor_id: UUID) -> None:
        """A visitor can block only so many seats without paying."""
        now = self.clock.now()
        ends = await self.repo.hold_ends_of(visitor_id, now)
        if len(ends) >= MAX_UNPAID:
            wait = (ends[len(ends) - MAX_UNPAID] - now).total_seconds()
            raise RateLimitedError(retry_after=max(1, math.ceil(wait)))

    async def _book(self, booking_id: UUID, quote: Quote, body: BookingIn) -> Booking:
        package = await self.seats.bookable(quote.package_id)
        await self.holds.release(quote.departure_id)
        date = await self.seats.check(package, quote.departure_id, quote.people, lock=True)
        now = self.clock.now()
        lead = body.lead_traveller
        booking = Booking(
            id=booking_id,
            booking_number=await self._free_number(),
            visitor_id=quote.visitor_id,
            quote_id=quote.id,
            package_id=package.id,
            departure_id=date.id,
            package_slug=package.slug,
            package_title=package.title,
            departure_date=date.start_date,
            people=quote.people,
            price_amount=quote.price_amount,
            price_currency=quote.price_currency,
            total_amount=quote.total_amount,
            paid_amount=0,
            status=HELD_STATUS,
            hold_expires_at=quote.expires_at + TIME_TO_PAY,
            lead_name=lead.full_name,
            lead_email=lead.email,
            lead_phone=lead.phone,
            lead_country=lead.country,
            note=body.note or None,
            created_at=now,
            updated_at=now,
            version=1,
        )
        await self.repo.add_booking(booking)
        await self.statuses.move_seats(date, booking.people, SeatState.NONE, SeatState.HELD)
        return booking

    async def _free_number(self) -> str:
        while await self.repo.number_is_taken(number := numbers.new_number()):
            pass
        return number

    async def list_mine(
        self, visitor_id: UUID, filters: BookingFilters
    ) -> tuple[list[BookingOut], int]:
        await self.holds.release_of(visitor_id)
        found, total = await self.repo.page_of(visitor_id, filters)
        shown = await self._show_all(found)
        await self.session.commit()
        return shown, total

    async def _mine(self, visitor_id: UUID, number: str) -> Booking:
        """404 for a number that is unknown, malformed or someone else's."""
        found = None
        if numbers.WELL_FORMED.fullmatch(number):
            found = await self.repo.by_number(visitor_id, number)
        if found is None:
            raise NotFoundError
        return found

    async def get_mine(self, visitor_id: UUID, number: str) -> BookingOut:
        await self.holds.release_of(visitor_id)
        booking = await self._mine(visitor_id, number)
        shown = await self._show(booking)
        await self.session.commit()
        return shown

    async def _change(
        self,
        visitor_id: UUID,
        number: str,
        status: str,
        meta: RequestMeta,
        reason: str | None = None,
    ) -> Booking:
        found = await self._mine(visitor_id, number)
        await self.holds.release(found.departure_id)
        date = await self.seats.lock(found.departure_id)
        booking = await self.repo.booking(found.id, lock=True)
        if reason is not None:
            booking.cancel_reason = reason
            booking.cancel_requested_at = self.clock.now()
        await self.statuses.change(
            date, booking, status, Actor("visitor", visitor_id, "Visitor"), meta
        )
        return booking

    async def cancel(self, visitor_id: UUID, number: str, meta: RequestMeta) -> BookingOut:
        """Only while it is unpaid. Its seats are free again."""
        booking = await self._change(visitor_id, number, "cancelled", meta)
        if await self.repo.has_pending_payment(booking.id):
            raise ConflictError  # the provider is still deciding
        shown = await self._show(booking)
        await self.session.commit()
        return shown

    async def request_cancellation(
        self, visitor_id: UUID, number: str, body: CancellationRequestIn, meta: RequestMeta
    ) -> BookingOut:
        """For a confirmed booking. It keeps its seats until the owner decides."""
        booking = await self._change(
            visitor_id, number, "cancellation_requested", meta, body.reason
        )
        shown = await self._show(booking)
        await self.session.commit()
        return shown
