"""Sample bookings for development, loaded by `chautari seed`.

They take seats that the content already counts as booked, so the seats left on the site
stay the same.
"""

import secrets
from datetime import datetime, timedelta
from typing import Annotated
from uuid import UUID

from pydantic import Field
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.clock import Clock
from app.core.errors import NotFoundError
from app.core.passwords import PasswordHasher
from app.core.schemas import RequestModel
from app.modules.bookings.models import BOOKED_STATUSES, Booking, Payment, Quote
from app.modules.bookings.quotes import QUOTE_LIFETIME
from app.modules.bookings.repository import BookingRepository
from app.modules.bookings.schemas import BookingStatus, LeadTravellerIn, PaymentStatusValue
from app.modules.catalog.models import Departure, Package
from app.modules.catalog.seats import SeatService
from app.modules.visitors.samples import SampleVisitor, load_sample_visitor

ACCOUNTS_ARE_OLDER_BY = timedelta(days=90)
PAID = {"succeeded", "refunded"}


class SamplePayment(RequestModel):
    id: UUID
    status: PaymentStatusValue
    failure_code: str | None


class SampleBooking(RequestModel):
    id: UUID
    quote_id: UUID
    booking_number: str
    visitor_id: UUID
    departure_id: UUID
    people: Annotated[int, Field(ge=1, le=30)]
    status: BookingStatus
    days_ago: Annotated[int, Field(ge=0)]
    lead_traveller: LeadTravellerIn
    note: str
    cancel_reason: str | None
    payments: list[SamplePayment]


class Samples(RequestModel):
    visitors: list[SampleVisitor]
    bookings: list[SampleBooking]


class SampleService:
    """In the caller's transaction."""

    def __init__(self, session: AsyncSession, clock: Clock, hasher: PasswordHasher) -> None:
        self.session = session
        self.hasher = hasher
        self.clock = clock
        self.repo = BookingRepository(session)
        self.seats = SeatService(session, clock)

    async def load(self, samples: Samples) -> dict[str, int]:
        """Each visitor comes once, with their bookings. Later runs change nothing, also
        when the owner has changed or removed some of it."""
        created_at = self.clock.now() - ACCOUNTS_ARE_OLDER_BY
        new = set()
        for visitor in samples.visitors:
            unknown = await self.hasher.hash(secrets.token_urlsafe(32))
            if await load_sample_visitor(self.session, visitor, unknown, created_at):
                new.add(visitor.id)
        if not new:
            return {}
        mine = [sample for sample in samples.bookings if sample.visitor_id in new]
        loaded = [await self._load(sample) for sample in mine]
        return {"visitors": len(new), "bookings": sum(loaded)}

    async def _load(self, sample: SampleBooking) -> bool:
        """False for a date that no longer has room for it."""
        try:
            date = await self.seats.lock(sample.departure_id)
        except NotFoundError:
            return False
        if self._booked_at(sample).date() >= date.start_date:
            return False  # the trip left before the booking
        if date.status == "cancelled" or await self.repo.number_is_taken(sample.booking_number):
            return False
        if sample.status in BOOKED_STATUSES:
            free = date.seats_booked - await self.repo.booked_people(date.id)
            if sample.people > free:
                return False
        await self._add(sample, date, await self.seats.package_of(date))
        return True

    def _booked_at(self, sample: SampleBooking) -> datetime:
        return self.clock.now() - timedelta(days=sample.days_ago, hours=3)

    async def _add(self, sample: SampleBooking, date: Departure, package: Package) -> None:
        created_at = self._booked_at(sample)
        total = package.price_amount * sample.people
        paid = any(payment.status in PAID for payment in sample.payments)
        price = {
            "visitor_id": sample.visitor_id,
            "package_id": package.id,
            "departure_id": date.id,
            "people": sample.people,
            "price_amount": package.price_amount,
            "price_currency": package.price_currency,
            "total_amount": total,
            "created_at": created_at,
        }
        await self.repo.add_quote(
            Quote(id=sample.quote_id, expires_at=created_at + QUOTE_LIFETIME, **price)
        )
        lead = sample.lead_traveller
        changed_at = created_at + timedelta(hours=1)
        await self.repo.add_booking(
            Booking(
                id=sample.id,
                quote_id=sample.quote_id,
                booking_number=sample.booking_number,
                package_slug=package.slug,
                package_title=package.title,
                departure_date=date.start_date,
                paid_amount=total if paid else 0,
                status=sample.status,
                lead_name=lead.full_name,
                lead_email=lead.email,
                lead_phone=lead.phone,
                lead_country=lead.country,
                note=sample.note or None,
                cancel_reason=sample.cancel_reason,
                cancel_requested_at=changed_at if sample.cancel_reason else None,
                updated_at=changed_at,
                version=2,
                **price,
            )
        )
        for number, payment in enumerate(sample.payments):
            await self._pay(sample, payment, created_at + timedelta(minutes=2 + 5 * number), price)

    async def _pay(
        self,
        sample: SampleBooking,
        payment: SamplePayment,
        created_at: datetime,
        price: dict[str, object],
    ) -> None:
        settled_at = created_at + timedelta(minutes=2)
        await self.repo.add_payment(
            Payment(
                id=payment.id,
                booking_id=sample.id,
                provider="mock",
                provider_reference=f"MOCK-{payment.id}",
                status=payment.status,
                failure_code=payment.failure_code,
                amount=price["total_amount"],
                currency=price["price_currency"],
                expires_at=created_at + timedelta(minutes=15),
                verified_at=settled_at if payment.status in PAID else None,
                created_at=created_at,
                updated_at=settled_at,
            )
        )
