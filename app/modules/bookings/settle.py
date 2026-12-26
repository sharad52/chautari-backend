"""What the provider says about a payment, by webhook or when we ask (PY-03 to PY-06).

`SettleService.settle` is the only code that marks a payment as paid. Locks: departure,
booking, payment, like everywhere. No transaction is open while we ask the provider.
"""

import asyncio
from hashlib import sha256
from typing import Literal
from uuid import UUID

import structlog
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import Clock
from app.core.errors import NotFoundError
from app.core.outbox import add_outbox_message
from app.core.ratelimit import RateLimiter
from app.modules.admins.contact import active_admin_ids
from app.modules.audit.service import SYSTEM
from app.modules.bookings.emails import PAYMENT_RECEIVED, REFUND_NEEDED
from app.modules.bookings.holds import StatusChanger
from app.modules.bookings.limits import RETURNS
from app.modules.bookings.models import HELD_STATUS, Booking, Payment
from app.modules.bookings.provider import Event, PaymentProvider
from app.modules.bookings.repository import BookingRepository
from app.modules.bookings.schemas import PaymentStatusOut
from app.modules.catalog.models import Departure
from app.modules.catalog.seats import SeatService

LOOKUP_TIMEOUT_S = 5.0
OPEN = ("initiated", "pending")

Result = Literal["applied", "ignored", "mismatch", "unknown_payment", "refund_needed"]

logger = structlog.get_logger(__name__)


class SettleService:
    def __init__(self, session: AsyncSession, clock: Clock, provider: str) -> None:
        self.session = session
        self.clock = clock
        self.provider = provider
        self.repo = BookingRepository(session)
        self.seats = SeatService(session, clock)
        self.statuses = StatusChanger(session, clock)

    async def settle(self, event: Event) -> None:
        """Apply one verified message, once. One transaction."""
        event_id = await self.repo.claim_event(
            self.provider, event.id, event.outcome, self.clock.now()
        )
        if event_id is not None:
            # The way from the log to the stored message: nobody else hears about these.
            about = {
                "provider": self.provider,
                "outcome": event.outcome,
                "event_row": str(event_id),
            }
            payment = await self.repo.find_payment(event.payment_id)
            if payment is None:
                logger.error("payment_unknown", **about)
                result: Result = "unknown_payment"
            else:
                result = await self._apply(event, payment)
                if result == "mismatch":
                    logger.error("payment_mismatch", payment_id=str(payment.id), **about)
            await self.repo.finish_event(event_id, payment.id if payment else None, result)
        await self.session.commit()

    async def _apply(self, event: Event, found: Payment) -> Result:
        booking = await self.repo.booking(found.booking_id)
        date = await self.seats.lock(booking.departure_id)
        booking = await self.repo.booking(booking.id, lock=True)
        payment = await self.repo.payment(found.id, lock=True)
        if not await self._matches(event, payment):
            return "mismatch"
        payment.provider_reference = event.reference
        if event.outcome == "paid":
            return await self._paid(date, booking, payment)
        if payment.status not in OPEN or payment.status == event.outcome:
            return "ignored"
        payment.status = event.outcome
        payment.failure_code = "declined" if event.outcome == "failed" else None
        payment.updated_at = self.clock.now()
        return "applied"

    async def _matches(self, event: Event, payment: Payment) -> bool:
        """Provider, amount, currency and reference. If the provider answered too late we
        never learned the reference: then it must not belong to another payment."""
        if (payment.provider, payment.amount, payment.currency) != (
            self.provider,
            event.amount,
            event.currency,
        ):
            return False
        if payment.provider_reference is not None:
            return payment.provider_reference == event.reference
        return not await self.repo.reference_is_taken(self.provider, event.reference)

    async def _paid(self, date: Departure, booking: Booking, payment: Payment) -> Result:
        if payment.status in {"succeeded", "refunded"}:
            return "ignored"
        now = self.clock.now()
        payment.status, payment.failure_code = "succeeded", None
        payment.verified_at = payment.updated_at = now
        await self.session.flush()
        if booking.status != HELD_STATUS:
            await self._tell_refund_needed(payment)
            return "refund_needed"
        # Still held: also when the time to pay ended a moment ago, the seats are theirs.
        await self.repo.end_checkouts(booking.id, "replaced", now)
        booking.paid_amount = payment.amount
        await self.statuses.change(date, booking, "pending_confirmation", SYSTEM)
        await add_outbox_message(self.session, PAYMENT_RECEIVED, {"payment_id": str(payment.id)})
        return "applied"

    async def _tell_refund_needed(self, payment: Payment) -> None:
        """One message for each person, so a failing address does not stop the others."""
        logger.warning("payment_refund_needed", payment_id=str(payment.id))
        about = {"payment_id": str(payment.id)}
        await add_outbox_message(self.session, REFUND_NEEDED, about)
        for admin_id in await active_admin_ids(self.session):
            await add_outbox_message(
                self.session, REFUND_NEEDED, about | {"admin_id": str(admin_id)}
            )


class LookupService:
    def __init__(self, session: AsyncSession, clock: Clock, provider: PaymentProvider) -> None:
        self.session = session
        self.provider = provider
        self.settling = SettleService(session, clock, provider.name)

    async def ask(self, payment: Payment) -> bool:
        """Ask the provider how a payment ended and apply the answer. No transaction may
        be open. False if the provider did not answer."""
        if payment.provider_reference is None or not payment.is_unsettled:
            return True
        try:
            async with asyncio.timeout(LOOKUP_TIMEOUT_S):
                event = await self.provider.lookup(payment.provider_reference)
        except Exception as error:  # noqa: BLE001  # any fault of theirs; it may hold their data
            logger.warning(
                "payment_lookup_failed", payment_id=str(payment.id), error=type(error).__name__
            )
            return False
        if event is None:
            return True
        if event.payment_id != payment.id:
            logger.error("payment_lookup_mismatch", payment_id=str(payment.id))
            return True
        # Not every provider numbers its answers, and then its id says nothing about news.
        news = sha256(f"{event.reference} {event.outcome}".encode()).hexdigest()
        await self.settling.settle(event.model_copy(update={"id": f"lookup-{news}"}))
        return True


class ReturnService:
    """The browser came back. Its address says anything people like: we keep it for
    support, and ask the provider instead."""

    def __init__(
        self, session: AsyncSession, clock: Clock, limiter: RateLimiter, provider: PaymentProvider
    ) -> None:
        self.session = session
        self.clock = clock
        self.limiter = limiter
        self.repo = BookingRepository(session)
        self.lookups = LookupService(session, clock, provider)

    async def record(self, payment_id: str, params: dict[str, str], ip: str) -> PaymentStatusOut:
        await self.limiter.hit(RETURNS, ip)
        try:
            payment = await self.repo.find_payment(UUID(payment_id))
        except ValueError:
            payment = None
        if payment is None:
            raise NotFoundError
        clean = {_printable(name): _printable(value) for name, value in params.items()}
        await self.repo.keep_return(payment.id, clean)
        await self.session.commit()
        await self.lookups.ask(payment)
        payment = await self.repo.payment(payment.id)
        return PaymentStatusOut.of(payment, self.clock.now())


def _printable(value: str) -> str:
    return "".join(char for char in value if char.isprintable())
