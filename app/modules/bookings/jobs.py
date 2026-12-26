"""Jobs for bookings. Run twice, by two workers, or stopped halfway, they do no harm."""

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
CLEAN_TIMEOUT_S = 300
UNUSED_QUOTES_KEPT = timedelta(days=1)

logger = structlog.get_logger(__name__)


def _parts(ctx: Context) -> tuple[Database, OutboxDeps]:
    context = cast("dict[str, Any]", ctx)
    return context["db"], context["outbox_deps"]


async def _ask_first(
    db: Database, deps: OutboxDeps, provider: PaymentProvider, departure_id: UUID
) -> bool:
    """Someone may have paid without a word from the provider. False if it is down."""
    async with db.sessionmaker() as session:
        found = await BookingRepository(session).open_payments_of_ended_holds(
            departure_id, deps.clock.now()
        )
    for payment in found:
        async with db.sessionmaker() as session:
            if not await LookupService(session, deps.clock, provider).ask(payment):
                return False
    return True


async def expire_bookings(ctx: Context, /) -> int:
    """SAQ job, every minute: seats whose time to pay is over go back. One transaction per
    date, so a fault on one leaves the others alone. How many bookings expired."""
    db, deps = _parts(ctx)
    provider: PaymentProvider = cast("dict[str, Any]", ctx)["payment_provider"]
    answers = True
    async with db.sessionmaker() as session:
        dates = await HoldService(session, deps.clock).dates_to_release()
    expired = 0
    for departure_id in dates:
        if answers:  # a provider that is down is asked once, not for every date
            try:
                answers = await _ask_first(db, deps, provider, departure_id)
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
