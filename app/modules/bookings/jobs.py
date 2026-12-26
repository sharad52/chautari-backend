"""Jobs for bookings. Run twice, by two workers, or stopped halfway, they do no harm."""

import asyncio
from datetime import timedelta
from typing import Any, cast
from uuid import UUID

import structlog
from saq.types import Context

from app.core.db import Database
from app.core.outbox import OutboxDeps
from app.modules.bookings.holds import HoldService
from app.modules.bookings.idempotency import KEY_LIFETIME
from app.modules.bookings.provider import PaymentProvider
from app.modules.bookings.repository import BookingRepository
from app.modules.bookings.settle import LookupService

EXPIRE_TIMEOUT_S = 50
ASKING_S = 20  # of those: after that the seats go back without an answer
DOWN_AFTER = 2  # questions in a row without an answer: one may be about a single payment
ASK_TIMEOUT_S = 55
ASKED_AT_ONCE = 8
ASKED_FOR = timedelta(days=2)
CLEAN_TIMEOUT_S = 300
UNUSED_QUOTES_KEPT = timedelta(days=1)

logger = structlog.get_logger(__name__)


def _parts(ctx: Context) -> tuple[Database, OutboxDeps]:
    context = cast("dict[str, Any]", ctx)
    return context["db"], context["outbox_deps"]


async def _ask_first(
    db: Database, deps: OutboxDeps, provider: PaymentProvider, departure_id: UUID, faults: int
) -> int:
    """Someone may have paid without a word from the provider. How many questions in a row
    had no answer, counting the `faults` before this date."""
    async with db.sessionmaker() as session:
        found = await BookingRepository(session).open_payments_of_ended_holds(
            departure_id, deps.clock.now()
        )
    for payment in found:
        if faults >= DOWN_AFTER:
            break
        async with db.sessionmaker() as session:
            answered = await LookupService(session, deps.clock, provider).ask(payment)
        faults = 0 if answered else faults + 1
    return faults


async def expire_bookings(ctx: Context, /) -> int:
    """SAQ job, every minute: seats whose time to pay is over go back. One transaction per
    date, so a fault on one leaves the others alone. How many bookings expired."""
    db, deps = _parts(ctx)
    provider: PaymentProvider = cast("dict[str, Any]", ctx)["payment_provider"]
    faults = 0
    stop_asking = asyncio.get_running_loop().time() + ASKING_S
    async with db.sessionmaker() as session:
        dates = await HoldService(session, deps.clock).dates_to_release()
    expired = 0
    for departure_id in dates:
        if faults < DOWN_AFTER:
            try:
                async with asyncio.timeout_at(stop_asking):
                    faults = await _ask_first(db, deps, provider, departure_id, faults)
            except TimeoutError:  # `ask_about_payments` asks again
                faults = DOWN_AFTER
            except Exception:
                logger.exception("payment_lookup_not_applied", departure_id=str(departure_id))
        try:
            async with db.sessionmaker() as session:
                expired += await HoldService(session, deps.clock).release(departure_id)
                await session.commit()
        except Exception:  # alert on this event: the next run tries again
            logger.exception("booking_expiry_failed", departure_id=str(departure_id))
    if expired:
        logger.info("bookings_expired", expired=expired)
    return expired


async def clean_booking_records(ctx: Context, /) -> None:
    """SAQ job, daily: forget old idempotency keys and prices nobody booked."""
    db, deps = _parts(ctx)
    now = deps.clock.now()
    async with db.sessionmaker() as session:
        repo = BookingRepository(session)
        await repo.delete_keys(before=now - KEY_LIFETIME)
        await repo.delete_unused_quotes(expired_before=now - UNUSED_QUOTES_KEPT)
        await session.commit()


async def ask_about_payments(ctx: Context, /) -> None:
    """SAQ job, every minute: a payment can succeed without a word from the provider, also
    after we gave the seats away. Then the money is recorded and someone sends it back."""
    db, deps = _parts(ctx)
    provider: PaymentProvider = cast("dict[str, Any]", ctx)["payment_provider"]
    now = deps.clock.now()
    async with db.sessionmaker() as session:
        found = await BookingRepository(session).payments_to_ask_about(
            now, started_after=now - ASKED_FOR, limit=ASKED_AT_ONCE
        )
    for payment in found:
        async with db.sessionmaker() as session:
            # First: one that always fails must not keep the others waiting.
            await BookingRepository(session).mark_asked(payment.id, now)
            await session.commit()
        try:
            async with db.sessionmaker() as session:
                if not await LookupService(session, deps.clock, provider).ask(payment):
                    return  # it is down: the next run goes on with the others
        except Exception:
            logger.exception("payment_lookup_not_applied", payment_id=str(payment.id))
