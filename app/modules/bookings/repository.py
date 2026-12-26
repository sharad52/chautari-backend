"""The only place that queries the booking tables."""

from collections.abc import Collection, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
from uuid import UUID

from sqlalchemy import ColumnElement, and_, case, delete, exists, func, not_, or_, select, update
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.ids import new_id
from app.core.pagination import has_words, ordering
from app.modules.bookings.models import (
    BOOKED_STATUSES,
    HELD_STATUS,
    Booking,
    IdempotencyKey,
    Payment,
    PaymentEvent,
    Quote,
)
from app.modules.bookings.schemas import (
    AdminBookingFilters,
    AdminPaymentFilters,
    BookingFilters,
    PaymentStatusValue,
)

_SORTS = {
    "createdAt": (Booking.created_at, Booking.id),
    "departureDate": (Booking.departure_date, Booking.created_at, Booking.id),
}


def _ended(now: datetime) -> tuple[ColumnElement[bool], ...]:
    return Booking.status == HELD_STATUS, Booking.hold_expires_at <= now


def _shown_as(status: PaymentStatusValue, now: datetime) -> ColumnElement[bool]:
    """The same rule as `Payment.shown`."""
    over = and_(Payment.status == "initiated", Payment.expires_at <= now)
    if status == "cancelled":
        return or_(Payment.status == status, over)
    return and_(Payment.status == status, ~over)


@dataclass(frozen=True)
class Waiting:
    """How many bookings the owner should look at."""

    to_confirm: int
    to_cancel: int
    failed_payments: int


_FORGOTTEN = "deleted@deleted.invalid"
_LONGEST_WAIT = timedelta(hours=6)


class BookingRepository:
    def __init__(self, session: AsyncSession) -> None:
        self.session = session

    # ---- quotes and keys

    async def add_quote(self, quote: Quote) -> None:
        self.session.add(quote)
        await self.session.flush()

    async def quote_of(self, visitor_id: UUID, quote_id: UUID) -> Quote | None:
        query = select(Quote).where(Quote.id == quote_id, Quote.visitor_id == visitor_id)
        return await self.session.scalar(query)

    async def quote_is_used(self, quote_id: UUID) -> bool:
        query = select(Booking.id).where(Booking.quote_id == quote_id)
        return await self.session.scalar(query) is not None

    async def claim_key(self, row: IdempotencyKey, forgotten_before: datetime) -> bool:
        """Whether the key is new, or old enough to be used again. Waits for another
        request with the same key to finish."""
        values = {
            "body_hash": row.body_hash,
            "result_id": row.result_id,
            "created_at": row.created_at,
        }
        name = {"visitor_id": row.visitor_id, "operation": row.operation, "key": row.key}
        claimed = await self.session.scalar(
            insert(IdempotencyKey)
            .values(**name, **values)
            .on_conflict_do_update(
                index_elements=list(name),
                set_=values,
                where=IdempotencyKey.created_at <= forgotten_before,
            )
            .returning(IdempotencyKey.key)
        )
        return claimed is not None

    async def key(self, visitor_id: UUID, operation: str, key: UUID) -> IdempotencyKey:
        return await self.session.get_one(IdempotencyKey, (visitor_id, operation, key))

    async def delete_keys(
        self, *, visitor_id: UUID | None = None, before: datetime | None = None
    ) -> None:
        query = delete(IdempotencyKey)
        if visitor_id is not None:
            query = query.where(IdempotencyKey.visitor_id == visitor_id)
        if before is not None:
            query = query.where(IdempotencyKey.created_at <= before)
        await self.session.execute(query)

    async def delete_unused_quotes(
        self, *, visitor_id: UUID | None = None, expired_before: datetime | None = None
    ) -> None:
        query = delete(Quote).where(~exists().where(Booking.quote_id == Quote.id))
        if visitor_id is not None:
            query = query.where(Quote.visitor_id == visitor_id)
        if expired_before is not None:
            query = query.where(Quote.expires_at <= expired_before)
        await self.session.execute(query)

    # ---- bookings

    async def add_booking(self, booking: Booking) -> None:
        self.session.add(booking)
        await self.session.flush()

    async def number_is_taken(self, number: str) -> bool:
        query = select(Booking.id).where(Booking.booking_number == number)
        return await self.session.scalar(query) is not None

    async def booking(self, booking_id: UUID, *, lock: bool = False) -> Booking:
        return await self.session.get_one(
            Booking, booking_id, with_for_update=lock or None, populate_existing=True
        )

    async def find_booking(self, booking_id: UUID) -> Booking | None:
        return await self.session.get(Booking, booking_id)

    async def by_number(self, visitor_id: UUID, number: str) -> Booking | None:
        """Of this visitor only: anyone else's looks like one that does not exist."""
        query = select(Booking).where(
            Booking.booking_number == number, Booking.visitor_id == visitor_id
        )
        return await self.session.scalar(query)

    async def page_of(
        self, visitor_id: UUID, filters: BookingFilters
    ) -> tuple[Sequence[Booking], int]:
        return await self._page([Booking.visitor_id == visitor_id], filters)

    async def admin_page(
        self, filters: AdminBookingFilters, now: datetime
    ) -> tuple[Sequence[Booking], int]:
        wanted: list[ColumnElement[bool]] = []
        if filters.q is not None:
            columns = (Booking.booking_number, Booking.lead_name, Booking.lead_email)
            wanted.append(has_words(filters.q, *columns))
        if filters.status is not None:
            ended = and_(*_ended(now))
            if filters.status == "expired":  # as it is shown
                wanted.append(or_(Booking.status == "expired", ended))
            else:
                wanted.append(and_(Booking.status == filters.status, not_(ended)))
        if filters.package_id is not None:
            wanted.append(Booking.package_id == filters.package_id)
        if filters.departure_from is not None:
            wanted.append(Booking.departure_date >= filters.departure_from)
        if filters.departure_to is not None:
            wanted.append(Booking.departure_date <= filters.departure_to)
        return await self._page(wanted, filters)

    async def _page(
        self, wanted: Sequence[ColumnElement[bool]], filters: BookingFilters
    ) -> tuple[Sequence[Booking], int]:
        count = select(func.count()).select_from(Booking).where(*wanted)
        total = await self.session.scalar(count)
        query = select(Booking).where(*wanted).order_by(*ordering(filters.sort, _SORTS))
        rows = await self.session.scalars(query.offset(filters.offset).limit(filters.page_size))
        return rows.all(), total or 0

    async def waiting(self, now: datetime) -> Waiting:
        last_payment = (
            select(Payment.status)
            .where(Payment.booking_id == Booking.id)
            .order_by(Payment.created_at.desc(), Payment.id.desc())
            .limit(1)
            .scalar_subquery()
        )
        held = and_(Booking.status == HELD_STATUS, Booking.hold_expires_at > now)
        failed = and_(held, last_payment == "failed")
        row = (
            await self.session.execute(
                select(
                    func.count().filter(Booking.status == "pending_confirmation"),
                    func.count().filter(Booking.status == "cancellation_requested"),
                    func.count().filter(failed),
                ).where(
                    Booking.status.in_(
                        ("pending_confirmation", "cancellation_requested", HELD_STATUS)
                    )
                )
            )
        ).one()
        return Waiting(*row)

    async def counts_of(self, visitor_ids: Collection[UUID]) -> dict[UUID, int]:
        query = (
            select(Booking.visitor_id, func.count())
            .where(Booking.visitor_id.in_(visitor_ids))
            .group_by(Booking.visitor_id)
        )
        return {row[0]: row[1] for row in await self.session.execute(query)}

    async def numbers_of(self, visitor_id: UUID) -> Sequence[str]:
        query = (
            select(Booking.booking_number)
            .where(Booking.visitor_id == visitor_id)
            .order_by(Booking.created_at.desc(), Booking.id.desc())
        )
        return (await self.session.scalars(query)).all()

    async def paid_bookings_on(self, departure_id: UUID) -> Sequence[Booking]:
        """Those that have seats, the oldest first."""
        query = (
            select(Booking)
            .where(Booking.departure_id == departure_id, Booking.status.in_(BOOKED_STATUSES))
            .order_by(Booking.created_at, Booking.id)
        )
        return (await self.session.scalars(query)).all()

    async def booked_people(self, departure_id: UUID) -> int:
        query = select(func.coalesce(func.sum(Booking.people), 0)).where(
            Booking.departure_id == departure_id, Booking.status.in_(BOOKED_STATUSES)
        )
        return await self.session.scalar(query) or 0

    async def hold_ends_of(self, visitor_id: UUID, now: datetime) -> Sequence[datetime]:
        """When the unpaid bookings of a visitor let go of their seats, the soonest first."""
        query = (
            select(Booking.hold_expires_at)
            .where(Booking.visitor_id == visitor_id, Booking.status == HELD_STATUS)
            .where(Booking.hold_expires_at > now)
            .order_by(Booking.hold_expires_at)
        )
        return [end for end in await self.session.scalars(query) if end is not None]

    # ---- payments

    async def payments_by_booking(self, bookings: Sequence[Booking]) -> dict[UUID, list[Payment]]:
        payments: dict[UUID, list[Payment]] = {booking.id: [] for booking in bookings}
        for payment in await self.payments_of(list(payments)):
            payments[payment.booking_id].append(payment)
        return payments

    async def add_payment(self, payment: Payment) -> None:
        self.session.add(payment)
        await self.session.flush()

    async def payment(self, payment_id: UUID, *, lock: bool = False) -> Payment:
        return await self.session.get_one(
            Payment, payment_id, with_for_update=lock or None, populate_existing=True
        )

    async def payment_with_number(self, payment_id: UUID) -> tuple[Payment, str] | None:
        """With the number of its booking."""
        query = select(Payment, Booking.booking_number).join(
            Booking, Payment.booking_id == Booking.id
        )
        row = (await self.session.execute(query.where(Payment.id == payment_id))).one_or_none()
        return None if row is None else (row[0], row[1])

    async def payment_page(
        self, filters: AdminPaymentFilters, now: datetime
    ) -> tuple[list[tuple[Payment, str]], int]:
        wanted: list[ColumnElement[bool]] = []
        if filters.q is not None:
            columns = (Booking.booking_number, Payment.provider_reference)
            wanted.append(has_words(filters.q, *columns))
        if filters.status is not None:
            wanted.append(_shown_as(filters.status, now))
        query = (
            select(Payment, Booking.booking_number)
            .join(Booking, Payment.booking_id == Booking.id)
            .where(*wanted)
        )
        count = select(func.count()).select_from(query.subquery())
        total = await self.session.scalar(count) or 0
        order = ordering(filters.sort, {"createdAt": (Payment.created_at, Payment.id)})
        rows = await self.session.execute(
            query.order_by(*order).offset(filters.offset).limit(filters.page_size)
        )
        return [(row[0], row[1]) for row in rows], total

    async def payment_that_paid(self, booking_id: UUID) -> Payment | None:
        """Not just one that succeeded: another may have arrived when it was paid already."""
        query = (
            select(Payment)
            .join(PaymentEvent, PaymentEvent.payment_id == Payment.id)
            .where(Payment.booking_id == booking_id, PaymentEvent.result == "applied")
            .where(PaymentEvent.outcome == "paid")
        )
        return await self.session.scalar(query.limit(1))

    async def payments_of(self, booking_ids: Sequence[UUID]) -> Sequence[Payment]:
        """The oldest first."""
        query = (
            select(Payment)
            .where(Payment.booking_id.in_(booking_ids))
            .order_by(Payment.created_at, Payment.id)
            .execution_options(populate_existing=True)
        )
        return (await self.session.scalars(query)).all()

    async def has_pending_payment(self, booking_id: UUID) -> bool:
        query = select(Payment.id).where(
            Payment.booking_id == booking_id, Payment.status == "pending"
        )
        return await self.session.scalar(query) is not None

    async def end_checkouts(self, booking_id: UUID, reason: str, now: datetime) -> None:
        """Nobody is sent to these any more. If one is paid all the same, that money is
        recorded and has to go back."""
        await self.session.execute(
            update(Payment)
            .where(Payment.booking_id == booking_id, Payment.status == "initiated")
            .values(
                status="cancelled",
                failure_code=case((Payment.expires_at <= now, "expired"), else_=reason),
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        )

    async def find_payment(self, payment_id: UUID) -> Payment | None:
        return await self.session.get(Payment, payment_id)

    async def reference_is_taken(self, provider: str, reference: str) -> bool:
        query = select(Payment.id).where(
            Payment.provider == provider, Payment.provider_reference == reference
        )
        return await self.session.scalar(query) is not None

    async def keep_return(self, payment_id: UUID, params: dict[str, str]) -> None:
        await self.session.execute(
            update(Payment)
            .where(Payment.id == payment_id)
            .where(  # nothing about someone who has deleted their account
                exists().where(Booking.id == Payment.booking_id, Booking.lead_email != _FORGOTTEN)
            )
            .values(return_params=params)
            .execution_options(synchronize_session=False)
        )

    async def claim_event(
        self, provider: str, event_id: str, outcome: str, now: datetime
    ) -> UUID | None:
        """None if this message was handled before. Waits for another request that is
        handling it now."""
        return await self.session.scalar(
            insert(PaymentEvent)
            .values(
                id=new_id(),
                provider=provider,
                event_id=event_id,
                outcome=outcome,
                result="ignored",
                received_at=now,
            )
            .on_conflict_do_nothing(index_elements=["provider", "event_id"])
            .returning(PaymentEvent.id)
        )

    async def finish_event(self, event_id: UUID, payment_id: UUID | None, result: str) -> None:
        await self.session.execute(
            update(PaymentEvent)
            .where(PaymentEvent.id == event_id)
            .values(payment_id=payment_id, result=result)
            .execution_options(synchronize_session=False)
        )

    async def open_payments_of_ended_holds(
        self, departure_id: UUID, now: datetime
    ) -> Sequence[Payment]:
        query = (
            select(Payment)
            .join(Booking, Payment.booking_id == Booking.id)
            .where(Booking.departure_id == departure_id, *_ended(now))
            .where(Payment.status.in_(("initiated", "pending")))
            .order_by(Payment.id)
        )
        return (await self.session.scalars(query)).all()

    async def payments_to_ask_about(
        self, now: datetime, *, started_after: datetime, limit: int
    ) -> Sequence[Payment]:
        """Without a final word from the provider. Each is due again when as much time has
        passed since the last question as had passed before it, or six hours."""
        ours = and_(Payment.status == "cancelled", Payment.failure_code.is_not(None))
        waited = func.least(Payment.asked_at - Payment.created_at, _LONGEST_WAIT)
        over = and_(Payment.status == "initiated", Payment.expires_at <= now)
        query = (
            select(Payment)
            .where(Payment.provider_reference.is_not(None), Payment.created_at > started_after)
            .where(or_(Payment.status == "pending", ours, over))
            .where(
                or_(
                    Payment.asked_at.is_(None),
                    Payment.asked_at + waited <= now,
                )
            )
            .order_by(Payment.asked_at.nulls_first(), Payment.id)
            .limit(limit)
        )
        return (await self.session.scalars(query)).all()

    async def mark_asked(self, payment_id: UUID, now: datetime) -> None:
        await self.session.execute(
            update(Payment)
            .where(Payment.id == payment_id)
            .values(asked_at=now)
            .execution_options(synchronize_session=False)
        )

    # ---- holds that have ended

    async def departures_with_ended_holds(
        self,
        now: datetime,
        *,
        visitor_id: UUID | None = None,
        departure_id: UUID | None = None,
    ) -> Sequence[UUID]:
        query = select(Booking.departure_id).where(*_ended(now)).distinct()
        if visitor_id is not None:
            query = query.where(Booking.visitor_id == visitor_id)
        if departure_id is not None:
            query = query.where(Booking.departure_id == departure_id)
        return (await self.session.scalars(query.order_by(Booking.departure_id))).all()

    async def ended_seats(self, now: datetime) -> dict[UUID, int]:
        query = (
            select(Booking.departure_id, func.sum(Booking.people))
            .where(*_ended(now))
            .group_by(Booking.departure_id)
        )
        return {row[0]: row[1] for row in await self.session.execute(query)}

    async def lock_ended_holds(self, departure_id: UUID, now: datetime) -> Sequence[Booking]:
        """The departure is locked already."""
        query = (
            select(Booking)
            .where(Booking.departure_id == departure_id, *_ended(now))
            .order_by(Booking.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return (await self.session.scalars(query)).all()

    # ---- a visitor who leaves

    async def held_dates_of(self, visitor_id: UUID) -> Sequence[UUID]:
        query = (
            select(Booking.departure_id)
            .where(Booking.visitor_id == visitor_id, Booking.status == HELD_STATUS)
            .distinct()
            .order_by(Booking.departure_id)
        )
        return (await self.session.scalars(query)).all()

    async def lock_unpaid(self, visitor_id: UUID, departure_id: UUID) -> Sequence[Booking]:
        """The departure is locked already, so these are the ones still unpaid now."""
        query = (
            select(Booking)
            .where(Booking.visitor_id == visitor_id, Booking.departure_id == departure_id)
            .where(Booking.status == HELD_STATUS)
            .order_by(Booking.id)
            .with_for_update()
            .execution_options(populate_existing=True)
        )
        return (await self.session.scalars(query)).all()

    async def forget_never_paid(self, visitor_id: UUID, now: datetime) -> None:
        """Take the person out of the bookings that never got any money."""
        paid = exists().where(
            Payment.booking_id == Booking.id, Payment.status.in_(("succeeded", "refunded"))
        )
        of_theirs = (Booking.visitor_id == visitor_id, Booking.paid_amount == 0)
        # Bookings before payments, like everyone; then nothing can be paid in between.
        await self.session.execute(
            select(Booking.id).where(*of_theirs).order_by(Booking.id).with_for_update()
        )
        never_paid = (await self.session.scalars(select(Booking.id).where(*of_theirs, ~paid))).all()
        await self.session.execute(
            update(Payment)
            .where(Payment.booking_id.in_(never_paid))
            .values(return_params=None)
            .execution_options(synchronize_session=False)
        )
        await self.session.execute(
            update(Booking)
            .where(Booking.id.in_(never_paid))
            .values(
                lead_name="Deleted visitor",
                lead_email=_FORGOTTEN,
                lead_phone="+10000000",
                lead_country="ZZ",  # ISO 3166: free for private use, and here for "unknown"
                note=None,
                cancel_reason=None,
                cancel_requested_at=None,
                updated_at=now,
            )
            .execution_options(synchronize_session=False)
        )
