"""Tables for quotes, bookings and payments. Amounts are minor units (paisa, cents)."""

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
    UniqueConstraint,
    text,
)
from sqlalchemy.dialects.postgresql import JSONB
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
        # The admin list.
        Index("ix_bookings_created_at", "created_at", "id"),
        Index("ix_bookings_departure_date", "departure_date", "created_at"),
        Index("ix_bookings_status_created_at", "status", "created_at"),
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
    # What the owner wrote with the last decision. Personal data: only for the email.
    decision_reason: Mapped[str | None] = mapped_column(String(500))
    cancel_reason: Mapped[str | None] = mapped_column(Text)
    cancel_requested_at: Mapped[datetime | None] = _when(nullable=True)
    created_at: Mapped[datetime] = _when()
    updated_at: Mapped[datetime] = _when()
    version: Mapped[int] = mapped_column(Integer, default=1)


# The provider has not said how these ended. Only we have a reason to call one cancelled.
_UNSETTLED = (
    "provider_reference IS NOT NULL AND (status IN ('initiated', 'pending')"
    " OR (status = 'cancelled' AND failure_code IS NOT NULL))"
)


class Payment(Base):
    """One checkout at the provider. No card data, and nothing the provider sent."""

    __tablename__ = "payments"
    __table_args__ = (
        UniqueConstraint("provider", "provider_reference"),
        CheckConstraint(
            "status IN ('initiated', 'pending', 'succeeded', 'failed', 'cancelled', 'refunded')",
            name="status_known",
        ),
        CheckConstraint("amount > 0", name="amount_positive"),
        CheckConstraint("currency IN ('NPR', 'USD')", name="currency_known"),
        CheckConstraint(
            "status NOT IN ('succeeded', 'refunded') OR verified_at IS NOT NULL",
            name="paid_is_verified",
        ),
        Index("ix_payments_booking_id_created_at", "booking_id", "created_at"),
        Index("ix_payments_created_at", "created_at", "id"),  # the admin list
        Index("ix_payments_unsettled", "created_at", postgresql_where=text(_UNSETTLED)),
        # A booking has at most one payment that may still succeed.
        Index(
            "uq_payments_one_open",
            "booking_id",
            unique=True,
            postgresql_where=text("status IN ('initiated', 'pending')"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=new_id)
    booking_id: Mapped[UUID] = mapped_column(ForeignKey("bookings.id", ondelete="RESTRICT"))
    provider: Mapped[str] = mapped_column(String(30))
    provider_reference: Mapped[str | None] = mapped_column(String(100))
    status: Mapped[str] = mapped_column(String(20))
    amount: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str] = mapped_column(String(3))
    checkout_url: Mapped[str | None] = mapped_column(Text)
    failure_code: Mapped[str | None] = mapped_column(String(50))
    # What the address said when the browser came back. For support: it proves nothing.
    return_params: Mapped[dict[str, str] | None] = mapped_column(JSONB)
    expires_at: Mapped[datetime] = _when()
    verified_at: Mapped[datetime | None] = _when(nullable=True)
    asked_at: Mapped[datetime | None] = _when(nullable=True)
    created_at: Mapped[datetime] = _when()
    updated_at: Mapped[datetime] = _when()

    @property
    def is_unsettled(self) -> bool:
        ours = self.status == "cancelled" and self.failure_code is not None
        return self.provider_reference is not None and (
            self.status in {"initiated", "pending"} or ours
        )

    def shown(self, now: datetime) -> tuple[str, str | None]:
        """Status and failure code. A checkout nobody finished in time has ended, also
        before anything has written that down."""
        if self.status == "initiated" and self.expires_at <= now:
            return "cancelled", "expired"
        return self.status, self.failure_code


class PaymentEvent(Base):
    """A message from the provider that was handled: never twice, and never its content."""

    __tablename__ = "payment_events"
    __table_args__ = (UniqueConstraint("provider", "event_id"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=new_id)
    provider: Mapped[str] = mapped_column(String(30))
    event_id: Mapped[str] = mapped_column(String(100))
    payment_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("payments.id", ondelete="RESTRICT"), index=True
    )
    outcome: Mapped[str] = mapped_column(String(20))
    result: Mapped[str] = mapped_column(String(20))
    received_at: Mapped[datetime] = _when()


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
