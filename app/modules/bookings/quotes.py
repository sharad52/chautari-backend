"""Prices (BK-01). Worked out from the package now, and kept with the quote."""

from datetime import timedelta
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import Clock
from app.core.ids import new_id
from app.core.ratelimit import RateLimiter
from app.modules.bookings.holds import HoldService
from app.modules.bookings.limits import QUOTES
from app.modules.bookings.models import Quote
from app.modules.bookings.repository import BookingRepository
from app.modules.bookings.schemas import QuoteIn, QuoteOut
from app.modules.catalog.seats import SeatService

QUOTE_LIFETIME = timedelta(minutes=15)


class QuoteService:
    def __init__(self, session: AsyncSession, clock: Clock, limiter: RateLimiter) -> None:
        self.session = session
        self.clock = clock
        self.limiter = limiter
        self.repo = BookingRepository(session)
        self.seats = SeatService(session, clock)
        self.holds = HoldService(session, clock)

    async def create(self, visitor_id: UUID, body: QuoteIn) -> QuoteOut:
        await self.limiter.hit(QUOTES, str(visitor_id))
        package = await self.seats.bookable(body.package_id)
        await self.holds.release(body.departure_id)
        # Saved also if the quote is refused. And adding the quote touches the visitor, whom
        # others lock before a date: the date must be free again by then.
        await self.session.commit()
        await self.seats.check(package, body.departure_id, body.people, lock=False)
        now = self.clock.now()
        quote = Quote(
            id=new_id(),
            visitor_id=visitor_id,
            package_id=package.id,
            departure_id=body.departure_id,
            people=body.people,
            price_amount=package.price_amount,
            price_currency=package.price_currency,
            total_amount=package.price_amount * body.people,
            created_at=now,
            expires_at=now + QUOTE_LIFETIME,
        )
        await self.repo.add_quote(quote)
        await self.session.commit()
        return QuoteOut.of(quote)
