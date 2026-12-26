"""Tables for quotes and bookings. Amounts are minor units (paisa, cents)."""

from datetime import date, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    Date,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.ids import new_id


def _when(*, nullable: bool = False) -> Mapped[Any]:
    return mapped_column(DateTime(timezone=True), nullable=nullable)


def _price_checks() -> list[CheckConstraint]:
    return [
        CheckConstraint("people BETWEEN 1 AND 30", name="people_in_range"),
        CheckConstraint("price_currency IN ('NPR', 'USD')", name="currency_known"),
        CheckConstraint(
            "price_amount > 0 AND total_amount = price_amount::bigint * people",
            name="total_is_the_sum",
        ),
    ]


class Quote(Base):
    """A price the backend worked out. It holds no seats."""

    __tablename__ = "quotes"
    __table_args__ = (*_price_checks(),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=new_id)
    visitor_id: Mapped[UUID] = mapped_column(
        ForeignKey("visitors.id", ondelete="CASCADE"), index=True
    )
    package_id: Mapped[UUID] = mapped_column(
        ForeignKey("packages.id", ondelete="CASCADE"), index=True
    )
    departure_id: Mapped[UUID] = mapped_column(
        ForeignKey("departures.id", ondelete="CASCADE"), index=True
    )
    people: Mapped[int] = mapped_column(Integer)
    price_amount: Mapped[int] = mapped_column(Integer)
    price_currency: Mapped[str] = mapped_column(String(3))
    total_amount: Mapped[int] = mapped_column(BigInteger)
    created_at: Mapped[datetime] = _when()
    expires_at: Mapped[datetime] = _when()


# The statuses whose seats count as held and as booked on the departure.
BOOKED_STATUSES = ("pending_confirmation", "confirmed", "cancellation_requested")
HELD_STATUS = "pending_payment"


class Booking(Base):
    """What was agreed: title, date and price stay as they were when it was made."""

    __tablename__ = "bookings"
    __table_args__ = (
        *_price_checks(),
        CheckConstraint(
            "booking_number ~ '^HST-[A-HJ-NP-Z2-9]{6}$'", name="booking_number_well_formed"
        ),
        CheckConstraint(
            "status IN ('pending_payment', 'pending_confirmation', 'confirmed',"
            " 'cancellation_requested', 'cancelled', 'declined', 'expired')",
            name="status_known",
        ),
        CheckConstraint(
            "(status = 'pending_payment') = (hold_expires_at IS NOT NULL)",
            name="held_while_unpaid",
        ),
        CheckConstraint("paid_amount IN (0, total_amount)", name="paid_in_full_or_not"),
        CheckConstraint(
            "status NOT IN ('pending_confirmation', 'confirmed', 'cancellation_requested')"
            " OR paid_amount > 0",
            name="paid_before_confirmation",
        ),
        CheckConstraint(
            "(cancel_reason IS NULL) = (cancel_requested_at IS NULL)",
            name="cancellation_reason_with_time",
        ),
        CheckConstraint(
            "status <> 'cancellation_requested' OR cancel_requested_at IS NOT NULL",
            name="cancellation_was_requested",
        ),
        CheckConstraint("version >= 1", name="version_positive"),
        # Holds that may have ended: looked at before every booking and every minute.
        Index(
            "ix_bookings_held",
            "hold_expires_at",
            postgresql_where=text("status = 'pending_payment'"),
        ),
        Index("ix_bookings_visitor_id_created_at", "visitor_id", "created_at"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=new_id)
    booking_number: Mapped[str] = mapped_column(String(10), unique=True)
    visitor_id: Mapped[UUID] = mapped_column(ForeignKey("visitors.id", ondelete="RESTRICT"))
    # A quote makes one booking.
    quote_id: Mapped[UUID] = mapped_column(
        ForeignKey("quotes.id", ondelete="RESTRICT"), unique=True
    )
    package_id: Mapped[UUID] = mapped_column(
        ForeignKey("packages.id", ondelete="RESTRICT"), index=True
    )
    departure_id: Mapped[UUID] = mapped_column(
        ForeignKey("departures.id", ondelete="RESTRICT"), index=True
    )
    package_slug: Mapped[str] = mapped_column(String(80))
    package_title: Mapped[str] = mapped_column(String(120))
    departure_date: Mapped[date] = mapped_column(Date)
    people: Mapped[int] = mapped_column(Integer)
    price_amount: Mapped[int] = mapped_column(Integer)
    price_currency: Mapped[str] = mapped_column(String(3))
    total_amount: Mapped[int] = mapped_column(BigInteger)
    paid_amount: Mapped[int] = mapped_column(BigInteger, default=0)
    status: Mapped[str] = mapped_column(String(30))
    hold_expires_at: Mapped[datetime | None] = _when(nullable=True)
    lead_name: Mapped[str] = mapped_column(String(80))
    lead_email: Mapped[str] = mapped_column(String(254))
    lead_phone: Mapped[str] = mapped_column(String(16))
    lead_country: Mapped[str] = mapped_column(String(2))
    note: Mapped[str | None] = mapped_column(Text)
    cancel_reason: Mapped[str | None] = mapped_column(Text)
    cancel_requested_at: Mapped[datetime | None] = _when(nullable=True)
    created_at: Mapped[datetime] = _when()
    updated_at: Mapped[datetime] = _when()
    version: Mapped[int] = mapped_column(Integer, default=1)


class IdempotencyKey(Base):
    """What a repeated request gets instead of a second booking or payment."""

    __tablename__ = "idempotency_keys"

    visitor_id: Mapped[UUID] = mapped_column(
        ForeignKey("visitors.id", ondelete="CASCADE"), primary_key=True
    )
    operation: Mapped[str] = mapped_column(String(20), primary_key=True)
    key: Mapped[UUID] = mapped_column(primary_key=True)
    body_hash: Mapped[str] = mapped_column(String(64))
    result_id: Mapped[UUID]
    created_at: Mapped[datetime] = _when()
