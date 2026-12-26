"""Bodies of /bookings and /payments, matching docs/api/openapi.yaml. No request has a
price: a client that sends one gets 422."""

from datetime import datetime
from typing import Annotated, Self
from uuid import UUID

from pydantic import Field

from app.core.fields import MoneyOut
from app.core.schemas import RequestModel, ResponseModel
from app.modules.bookings.models import Quote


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
