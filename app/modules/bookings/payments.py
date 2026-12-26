"""Starting a payment (PY-01, PY-02).

Two short transactions with the call to the provider in between, so a slow provider never
holds a lock or a database connection.
"""

import asyncio
from datetime import timedelta
from urllib.parse import urlencode, urlsplit
from uuid import UUID

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import Clock
from app.core.config import Settings
from app.core.errors import AppError, ConflictError, ErrorCode, NotFoundError
from app.core.ids import new_id
from app.core.ratelimit import RateLimiter
from app.modules.bookings.holds import HoldService
from app.modules.bookings.idempotency import claim
from app.modules.bookings.limits import PAYMENTS
from app.modules.bookings.models import HELD_STATUS, Booking, Payment
from app.modules.bookings.provider import Checkout, PaymentProvider, Started
from app.modules.bookings.repository import BookingRepository
from app.modules.bookings.schemas import PaymentIn, PaymentStartOut
from app.modules.catalog.seats import SeatService
from app.modules.visitors.sessions import lock_active_visitor

CHECKOUT_LIFETIME = timedelta(minutes=15)
PROVIDER_TIMEOUT_S = 5.0

logger = structlog.get_logger(__name__)


def is_allowed(url: str, hosts: frozenset[str]) -> bool:
    """https on a listed host, without a port, a user name or odd characters."""
    if not url.isascii() or not url.isprintable() or " " in url or "\\" in url:
        return False
    try:
        parts = urlsplit(url)
    except ValueError:
        return False
    return parts.scheme == "https" and parts.netloc in hosts


class PaymentService:
    def __init__(
        self,
        session: AsyncSession,
        clock: Clock,
        limiter: RateLimiter,
        provider: PaymentProvider,
        settings: Settings,
    ) -> None:
        self.session = session
        self.clock = clock
        self.limiter = limiter
        self.provider = provider
        self.settings = settings
        self.repo = BookingRepository(session)
        self.seats = SeatService(session, clock)
        self.holds = HoldService(session, clock)

    async def start(self, visitor_id: UUID, body: PaymentIn, key: UUID) -> PaymentStartOut:
        await self.limiter.hit(PAYMENTS, str(visitor_id))
        payment, booking = await self._prepare(visitor_id, body, key)
        if payment.checkout_url is None:
            started = await self._ask_provider(payment, booking)
            payment = await self._keep(payment.id, started)
        return PaymentStartOut(
            payment_id=payment.id,
            redirect_url=payment.checkout_url or "",
            expires_at=payment.expires_at,
        )

    async def _prepare(
        self, visitor_id: UUID, body: PaymentIn, key: UUID
    ) -> tuple[Payment, Booking]:
        await lock_active_visitor(self.session, visitor_id)
        found = await self.repo.by_number(visitor_id, body.booking_number)
        if found is None:
            raise NotFoundError
        payment_id = new_id()
        first = await claim(
            self.repo,
            self.clock,
            owner=(visitor_id, "payment"),
            key=key,
            body=body,
            result_id=payment_id,
        )
        now = self.clock.now()
        if first is not None:
            payment = await self.repo.payment(first)
            if payment.shown(now)[0] != "initiated":
                raise ConflictError
            date = await self.seats.lock(found.departure_id)
            if date.status == "cancelled":
                raise ConflictError(code=ErrorCode.DEPARTURE_CANCELLED)
        else:
            payment = await self._new_payment(payment_id, found)
        await self.session.commit()
        return payment, found

    async def _new_payment(self, payment_id: UUID, found: Booking) -> Payment:
        await self.holds.release(found.departure_id)
        date = await self.seats.lock(found.departure_id)
        booking = await self.repo.booking(found.id, lock=True)
        if booking.status != HELD_STATUS or booking.hold_expires_at is None:
            raise ConflictError
        if date.status == "cancelled":
            raise ConflictError(code=ErrorCode.DEPARTURE_CANCELLED)
        if await self.repo.has_pending_payment(booking.id):
            raise ConflictError  # the provider is still deciding: never charge twice
        now = self.clock.now()
        await self.repo.end_checkouts(booking.id, "replaced", now)
        payment = Payment(
            id=payment_id,
            booking_id=booking.id,
            provider=self.provider.name,
            status="initiated",
            amount=booking.total_amount,
            currency=booking.price_currency,
            created_at=now,
            updated_at=now,
            expires_at=min(now + CHECKOUT_LIFETIME, booking.hold_expires_at),
        )
        await self.repo.add_payment(payment)
        return payment

    async def _ask_provider(self, payment: Payment, booking: Booking) -> Started | None:
        """No transaction is open. None if there is no checkout to send people to."""
        query = urlencode({"payment": str(payment.id), "booking": booking.booking_number})
        checkout = Checkout(
            payment_id=payment.id,
            booking_number=booking.booking_number,
            amount=payment.amount,
            currency=payment.currency,
            return_url=f"{self.settings.frontend_url.rstrip('/')}/payments/return?{query}",
            expires_at=payment.expires_at,
        )
        try:
            async with asyncio.timeout(PROVIDER_TIMEOUT_S):
                started = await self.provider.start(checkout)
        except Exception as error:  # noqa: BLE001  # any fault of theirs; the message may hold their data
            logger.error(  # noqa: TRY400
                "payment_provider_failed", payment_id=str(payment.id), error=type(error).__name__
            )
            return None
        if not is_allowed(started.url, self.settings.checkout_hosts):
            logger.error("payment_checkout_host_refused", payment_id=str(payment.id))
            return None
        return started

    async def _keep(self, payment_id: UUID, started: Started | None) -> Payment:
        """Save the checkout. The first one saved counts, if the same request ran twice."""
        payment = await self.repo.payment(payment_id, lock=True)
        open_now = payment.status == "initiated"
        if open_now and payment.checkout_url is None:
            if started is None:
                payment.status, payment.failure_code = "failed", "provider_unavailable"
            else:
                payment.checkout_url = started.url
                payment.provider_reference = started.reference
            payment.updated_at = self.clock.now()
        await self.session.commit()
        if payment.checkout_url is None and started is None:
            raise AppError(
                "The payment page cannot be reached. Please try again.",
                status_code=503,
                code=ErrorCode.SERVER,
            )
        if not open_now:  # cancelled or replaced while we were asking
            raise ConflictError
        return payment
