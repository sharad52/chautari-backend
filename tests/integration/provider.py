"""A payment provider the tests steer."""

import asyncio
from collections.abc import Mapping

from app.modules.bookings.provider import Checkout, Event, MockProvider, Started


class SteeredProvider:
    """The mock provider, unless told to answer slowly, wrongly or not at all."""

    def __init__(self, mock: MockProvider) -> None:
        self.name = mock.name
        self.mock = mock
        self.asked: list[Checkout] = []
        self.was_asked = asyncio.Event()
        self.fault: Exception | None = None
        self.url: str | None = None
        self.wait: asyncio.Event | None = None
        self.found: Event | None = None
        self.looked_up: list[str] = []

    async def start(self, checkout: Checkout) -> Started:
        self.asked.append(checkout)
        self.was_asked.set()
        if self.wait is not None:
            await self.wait.wait()
        if self.fault is not None:
            raise self.fault
        started = await self.mock.start(checkout)
        return Started(self.url, started.reference) if self.url else started

    def verify(self, headers: Mapping[str, str], body: bytes) -> Event:
        return self.mock.verify(headers, body)

    async def lookup(self, reference: str) -> Event | None:
        self.looked_up.append(reference)
        if self.fault is not None:
            raise self.fault
        return self.found
