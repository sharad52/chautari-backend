"""Jobs for bookings. Run twice, by two workers, or stopped halfway, they do no harm."""

from datetime import timedelta
from typing import Any, cast

import structlog
from saq.types import Context

from app.core.db import Database
from app.core.outbox import OutboxDeps
from app.modules.bookings.holds import HoldService
from app.modules.bookings.idempotency import KEY_LIFETIME
from app.modules.bookings.repository import BookingRepository

EXPIRE_TIMEOUT_S = 50
CLEAN_TIMEOUT_S = 300
UNUSED_QUOTES_KEPT = timedelta(days=1)

logger = structlog.get_logger(__name__)


def _parts(ctx: Context) -> tuple[Database, OutboxDeps]:
    context = cast("dict[str, Any]", ctx)
    return context["db"], context["outbox_deps"]


async def expire_bookings(ctx: Context, /) -> int:
    """SAQ job, every minute: seats whose time to pay is over go back. One transaction per
    date, so a fault on one leaves the others alone. How many bookings expired."""
    db, deps = _parts(ctx)
    async with db.sessionmaker() as session:
        dates = await HoldService(session, deps.clock).dates_to_release()
    expired = 0
    for departure_id in dates:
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
