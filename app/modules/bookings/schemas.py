"""Bodies of /bookings and /payments, matching docs/api/openapi.yaml. No request has a
price: a client that sends one gets 422."""

from collections.abc import Sequence
from datetime import date, datetime
from typing import Annotated, Any, Literal, Self
from uuid import UUID

from pydantic import Field

from app.core.fields import MoneyOut, Phone, Version, free_text
from app.core.pagination import PageMetaOut, PageParams, SearchText
from app.core.schemas import Email, FullName, RequestModel, ResponseModel, SparseModel
from app.modules.bookings.models import Booking, Payment, Quote


class QuoteIn(RequestModel):
    package_id: UUID
    departure_id: UUID
    people: Annotated[int, Field(strict=True, ge=1, le=30)]


class QuoteOut(ResponseModel):
    id: UUID
    package_id: UUID
    departure_id: UUID
    people: int
    price_per_person: MoneyOut
    total: MoneyOut
    expires_at: datetime

    @classmethod
    def of(cls, quote: Quote) -> Self:
        currency = quote.price_currency
        return cls.model_validate(
            {
                "id": quote.id,
                "package_id": quote.package_id,
                "departure_id": quote.departure_id,
                "people": quote.people,
                "price_per_person": {"amount": quote.price_amount, "currency": currency},
                "total": {"amount": quote.total_amount, "currency": currency},
                "expires_at": quote.expires_at,
            }
        )


class LeadTravellerIn(RequestModel):
    full_name: FullName
    email: Email
    phone: Phone
    country: Annotated[str, Field(pattern=r"^[A-Z]{2}$")]


class BookingIn(RequestModel):
    quote_id: UUID
    lead_traveller: LeadTravellerIn
    note: Annotated[str, free_text(1000)] = ""


class CancellationRequestIn(RequestModel):
    reason: Annotated[str, free_text(500)]


class BookingFilters(PageParams):
    sort: Literal["-createdAt", "departureDate"] = "-createdAt"


BookingStatus = Literal[
    "pending_payment",
    "pending_confirmation",
    "confirmed",
    "cancellation_requested",
    "cancelled",
    "declined",
    "expired",
]


PaymentStatusValue = Literal["initiated", "pending", "succeeded", "failed", "cancelled", "refunded"]


class LeadTravellerOut(ResponseModel):
    full_name: str
    email: str
    phone: str
    country: str


class SnapshotOut(ResponseModel):
    package_slug: str
    package_title: str
    departure_date: date
    price_per_person: MoneyOut


class CancellationRequestOut(ResponseModel):
    reason: str
    requested_at: datetime


class PaymentStatusOut(ResponseModel):
    id: UUID
    status: PaymentStatusValue
    amount: MoneyOut
    verified_at: datetime | None
    failure_code: str | None

    @classmethod
    def of(cls, payment: Payment, now: datetime, **more: Any) -> Self:
        status, failure_code = payment.shown(now)
        return cls.model_validate(
            more
            | {
                "id": payment.id,
                "status": status,
                "amount": {"amount": payment.amount, "currency": payment.currency},
                "verified_at": payment.verified_at,
                "failure_code": failure_code,
            }
        )


class PaymentIn(RequestModel):
    """Which booking, and nothing about the amount."""

    booking_number: Annotated[str, Field(pattern=r"^HST-[A-HJ-NP-Z2-9]{6}$")]


class PaymentStartOut(ResponseModel):
    payment_id: UUID
    redirect_url: str
    expires_at: datetime


class BookingOut(SparseModel, ResponseModel):
    id: UUID
    booking_number: str
    package_id: UUID
    departure_id: UUID
    snapshot: SnapshotOut
    people: int
    lead_traveller: LeadTravellerOut
    note: str | None
    total: MoneyOut
    amount_paid: MoneyOut
    status: BookingStatus
    hold_expires_at: datetime | None
    cancellation_request: CancellationRequestOut | None
    payments: list[PaymentStatusOut]
    created_at: datetime
    updated_at: datetime
    version: int

    @classmethod
    def of(cls, booking: Booking, payments: Sequence[Payment], now: datetime, **more: Any) -> Self:
        def money(amount: int) -> MoneyOut:
            return MoneyOut.model_validate({"amount": amount, "currency": booking.price_currency})

        request = None
        if booking.cancel_requested_at is not None:
            request = {"reason": booking.cancel_reason, "requested_at": booking.cancel_requested_at}
        columns = {
            name: getattr(booking, name)
            for name in cls.model_fields
            if name in Booking.__table__.columns
        }
        return cls.model_validate(
            columns
            | more
            | {
                "snapshot": {
                    "package_slug": booking.package_slug,
                    "package_title": booking.package_title,
                    "departure_date": booking.departure_date,
                    "price_per_person": money(booking.price_amount),
                },
                "lead_traveller": {
                    "full_name": booking.lead_name,
                    "email": booking.lead_email,
                    "phone": booking.lead_phone,
                    "country": booking.lead_country,
                },
                "total": money(booking.total_amount),
                "amount_paid": money(booking.paid_amount),
                "cancellation_request": request,
                "payments": [PaymentStatusOut.of(payment, now) for payment in payments],
            }
        )


class BookingPageOut(PageMetaOut):
    items: list[BookingOut]


class AdminBookingFilters(BookingFilters):
    q: SearchText | None = None
    status: BookingStatus | None = None
    package_id: UUID | None = None
    departure_from: date | None = None
    departure_to: date | None = None


class AdminBookingOut(BookingOut):
    visitor_id: UUID
    allowed_transitions: list[BookingStatus]


class BookingStatusChangeIn(RequestModel):
    """`to` is only asked for: whether the booking may go there is decided here."""

    to: BookingStatus
    reason: Annotated[str, free_text(500)] = ""
    version: Version


class AdminBookingPageOut(PageMetaOut):
    items: list[AdminBookingOut]


class AdminPaymentFilters(PageParams):
    q: SearchText | None = None
    sort: Literal["-createdAt"] = "-createdAt"
    status: PaymentStatusValue | None = None


class AdminPaymentOut(PaymentStatusOut):
    """Neither the address of the checkout nor what the browser said on its return."""

    booking_id: UUID
    booking_number: str
    provider: str
    provider_reference: str | None
    created_at: datetime


class AdminPaymentPageOut(PageMetaOut):
    items: list[AdminPaymentOut]
