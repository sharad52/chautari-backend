"""The only place that queries the booking tables."""

from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.bookings.models import Quote


class BookingRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    async def add_quote(self, quote: Quote) -> None:
        self.session.add(quote)
        await self.session.flush()
