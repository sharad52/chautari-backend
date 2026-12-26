"""What we need from a payment provider, and the test provider for development (PY-10).

A real provider gets its own class with the same methods. No card data passes through
here: people type it on the provider's own page.
"""

import base64
import hmac
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Annotated, Any, Literal, Protocol
from urllib.parse import urlencode
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field
from pydantic.alias_generators import to_camel

from app.core.clock import Clock
from app.core.config import Settings
from app.core.signing import is_signed, mac


class BadSignatureError(Exception):
    """The message does not come from the provider."""


@dataclass(frozen=True)
class Checkout:
    """What the provider is asked to collect, and where the browser goes afterwards."""

    payment_id: UUID
    booking_number: str
    amount: int
    currency: str
    return_url: str
    expires_at: datetime


@dataclass(frozen=True)
class Started:
    url: str
    reference: str


class Event(BaseModel):
    """What the provider says about a payment. Only a verified message becomes one."""

    model_config = ConfigDict(frozen=True, alias_generator=to_camel, populate_by_name=True)

    id: Annotated[str, Field(pattern=r"^[!-~]{1,100}$")]
    payment_id: UUID
    reference: Annotated[str, Field(pattern=r"^[!-~]{1,100}$")]
    outcome: Literal["paid", "failed", "cancelled", "pending"]
    amount: Annotated[int, Field(strict=True)]
    currency: Annotated[str, Field(max_length=3)]


class PaymentProvider(Protocol):
    @property
    def name(self) -> str: ...

    async def start(self, checkout: Checkout) -> Started:
        """Open a hosted checkout. Asked twice for one payment id, it opens only one."""

    def verify(self, headers: Mapping[str, str], body: bytes) -> Event:
        """Check the signature over the exact bytes, and only then read them."""

    async def lookup(self, reference: str) -> Event | None:
        """Ask the provider about a payment. None if it cannot tell."""


SIGNATURE_HEADER = "x-mock-signature"


class MockProvider:
    """No money moves. Its page is a separate program, for development only (PY-09)."""

    name = "mock"

    def __init__(self, settings: Settings, clock: Clock) -> None:
        self.url = settings.mock_checkout_url.rstrip("/")
        self.secret = settings.payment_webhook_secret.get_secret_value()
        self.clock = clock

    async def start(self, checkout: Checkout) -> Started:
        reference = f"MOCK-{checkout.payment_id}"
        details = {
            "paymentId": str(checkout.payment_id),
            "reference": reference,
            "bookingNumber": checkout.booking_number,
            "amount": checkout.amount,
            "currency": checkout.currency,
            "returnUrl": checkout.return_url,
            "expiresAt": checkout.expires_at.isoformat(),
        }
        packed = base64.urlsafe_b64encode(json.dumps(details).encode()).decode()
        signature = self._sign_address(packed)
        query = urlencode({"details": packed, "signature": signature})
        return Started(f"{self.url}/pay?{query}", reference)

    def _sign_address(self, packed: str) -> str:
        return mac(self.secret, b"checkout." + packed.encode())

    def read_checkout(self, packed: str, signature: str) -> dict[str, Any]:
        """For the test page: what `start` put in its address, if nobody changed it."""
        expected = self._sign_address(packed)
        if not self.secret or not hmac.compare_digest(expected.encode(), signature.encode()):
            raise BadSignatureError
        details: dict[str, Any] = json.loads(base64.urlsafe_b64decode(packed))
        return details

    def verify(self, headers: Mapping[str, str], body: bytes) -> Event:
        if not is_signed(self.secret, headers.get(SIGNATURE_HEADER), body, self.clock.now()):
            raise BadSignatureError
        return Event.model_validate_json(body)

    async def lookup(self, reference: str) -> Event | None:  # it keeps no records
        return None


def build_provider(settings: Settings, clock: Clock) -> PaymentProvider:
    if settings.payment_provider == MockProvider.name:
        return MockProvider(settings, clock)
    msg = f"PAYMENT_PROVIDER={settings.payment_provider}: there is no adapter for this provider"
    raise ValueError(msg)
