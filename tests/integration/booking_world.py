"""A trip to book and a visitor who books it."""

import asyncio
import json
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager, contextmanager
from dataclasses import dataclass
from datetime import timedelta
from typing import Any, cast
from uuid import uuid4

import httpx
from saq.types import Context
from sqlalchemy import event, text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.core.dates import nepal_date
from app.core.signing import sign
from tests.integration.conftest import Api, VerifiedVisitor, make_verified_visitor
from tests.integration.content_world import World

LEAD = {
    "fullName": "Asha Karki",
    "email": "asha@example.com",
    "phone": "+9779800000000",
    "country": "NP",
}


def day(world: World, offset: int) -> str:
    return (nepal_date(world.api.clock.now()) + timedelta(days=offset)).isoformat()


async def add_date(world: World, package: dict[str, Any], **fields: Any) -> dict[str, Any]:
    body = {"startDate": day(world, 30), "seatsTotal": 8} | fields
    made = await world.call("POST", f"packages/{package['id']}/departures", body)
    assert made.status_code == 201, made.text
    item: dict[str, Any] = made.json()
    return item


async def set_date(world: World, date_id: str, **columns: Any) -> None:
    """Straight into the table: past dates and taken seats cannot be made through the API."""
    names = ", ".join(f"{name} = :{name}" for name in columns)
    async with world.api.db.engine.begin() as conn:
        await conn.execute(
            text(f"UPDATE departures SET {names} WHERE id = :id"),  # noqa: S608  # our own names
            columns | {"id": date_id},
        )


async def seats(world: World, date_id: str) -> tuple[int, int]:
    """Held and booked."""
    async with world.api.db.engine.connect() as conn:
        row = (
            await conn.execute(
                text("SELECT seats_held, seats_booked FROM departures WHERE id = :id"),
                {"id": date_id},
            )
        ).one()
    return row[0], row[1]


async def blocked(world: World, wanted: int) -> None:
    """Wait until this many requests are waiting for a lock in our tables."""
    query = (
        "SELECT count(*) AS n FROM pg_stat_activity WHERE datname = current_database()"
        " AND wait_event_type = 'Lock' AND application_name = current_setting('application_name')"
    )
    async with asyncio.timeout(10):
        while (await rows(world, query))[0]["n"] < wanted:  # noqa: ASYNC110
            await asyncio.sleep(0.02)


@asynccontextmanager
async def holding(world: World, table: str, row_id: str) -> AsyncIterator[AsyncConnection]:
    """Someone else is changing this row; it is saved when the block ends."""
    async with world.api.db.engine.begin() as conn:
        query = f"SELECT 1 FROM {table} WHERE id = :id FOR UPDATE"  # noqa: S608
        await conn.execute(text(query), {"id": row_id})
        yield conn


@contextmanager
def counted_queries(world: World) -> Iterator[list[str]]:
    """What the app asks the database meanwhile."""
    engine = world.api.client._transport.app.state.db.engine.sync_engine  # type: ignore[attr-defined]
    asked: list[str] = []

    def count(_c: Any, _u: Any, statement: str, *_: Any) -> None:
        asked.append(statement)

    event.listen(engine, "before_cursor_execute", count)
    try:
        yield asked
    finally:
        event.remove(engine, "before_cursor_execute", count)


async def end_holds(world: World) -> None:
    """The time to pay is over for every unpaid booking, and no worker runs."""
    async with world.api.db.engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE bookings SET hold_expires_at = created_at WHERE status = 'pending_payment'"
            )
        )


@dataclass
class Traveller:
    """A signed-in visitor who books. `wait` moves the clock and keeps them signed in."""

    api: Api
    visitor: VerifiedVisitor

    async def call(
        self, method: str, path: str, json: Any = None, key: str | None = None, **params: Any
    ) -> httpx.Response:
        headers = self.visitor.auth | ({"Idempotency-Key": key} if key else {})
        return await self.api.client.request(
            method, f"/api/v1/{path}", json=json, params=params, headers=headers
        )

    async def wait(self, **delta: float) -> None:
        self.api.clock.advance(**delta)
        body = {"refreshToken": self.visitor.refresh_token}
        renewed = await self.api.client.post("/api/v1/auth/refresh", json=body)
        assert renewed.status_code == 200, renewed.text
        self.visitor.access_token = renewed.json()["accessToken"]
        self.visitor.refresh_token = renewed.json()["refreshToken"]

    async def ask_price(self, trip: "Trip", people: int = 2, **more: Any) -> httpx.Response:
        body = {"packageId": trip.package["id"], "departureId": trip.date["id"], "people": people}
        return await self.call("POST", "bookings/quote", body | more)

    async def quote(self, trip: "Trip", people: int = 2) -> dict[str, Any]:
        made = await self.ask_price(trip, people)
        assert made.status_code == 201, made.text
        quote: dict[str, Any] = made.json()
        return quote

    async def send_booking(
        self, quote: dict[str, Any], key: str | None = None, **more: Any
    ) -> httpx.Response:
        body = {"quoteId": quote["id"], "leadTraveller": LEAD} | more
        return await self.call("POST", "bookings", body, key or str(uuid4()))

    async def book(self, trip: "Trip", people: int = 2, **more: Any) -> dict[str, Any]:
        made = await self.send_booking(await self.quote(trip, people), **more)
        assert made.status_code == 201, made.text
        booking: dict[str, Any] = made.json()
        return booking

    async def send_payment(
        self, booking: dict[str, Any], key: str | None = None, **more: Any
    ) -> httpx.Response:
        body = {"bookingNumber": booking["bookingNumber"]} | more
        return await self.call("POST", "payments", body, key or str(uuid4()))

    async def pay(self, booking: dict[str, Any]) -> dict[str, Any]:
        """Start a checkout, not finish it."""
        made = await self.send_payment(booking)
        assert made.status_code == 201, made.text
        payment: dict[str, Any] = made.json()
        return payment

    async def read(self, number: str) -> dict[str, Any]:
        found = await self.call("GET", f"bookings/{number}")
        assert found.status_code == 200, found.text
        booking: dict[str, Any] = found.json()
        return booking


@dataclass
class Trip:
    """A published package and one of its dates."""

    package: dict[str, Any]
    date: dict[str, Any]


async def make_trip(world: World, **date: Any) -> Trip:
    package = await world.add("packages", publish=True)
    return Trip(package, await add_date(world, package, **date))


async def another_traveller(api: Api, name: str) -> Traveller:
    return Traveller(api, await make_verified_visitor(api, f"{name}@example.com"))


async def force_status(world: World, booking_id: str, status: str) -> None:
    """Put a booking in a status, with the money, times and seats that go with it."""
    held = status == "pending_payment"
    booked = status in {"pending_confirmation", "confirmed", "cancellation_requested"}
    async with world.api.db.engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE bookings SET status = :status,"
                " paid_amount = CASE WHEN :paid THEN total_amount ELSE 0 END,"
                " hold_expires_at = CASE WHEN :held THEN hold_expires_at END,"
                " cancel_reason = CASE WHEN :asked THEN 'Ill' END,"
                " cancel_requested_at = CASE WHEN :asked THEN created_at END"
                " WHERE id = :id"
            ),
            {
                "status": status,
                "id": booking_id,
                "held": held,
                "paid": booked or status == "declined",
                "asked": status == "cancellation_requested",
            },
        )
        await conn.execute(
            text(
                "UPDATE departures SET seats_held = CASE WHEN :held THEN people ELSE 0 END,"
                " seats_booked = CASE WHEN :booked THEN people ELSE 0 END"
                " FROM bookings WHERE departure_id = departures.id AND bookings.id = :id"
            ),
            {"held": held, "booked": booked, "id": booking_id},
        )


async def audited(world: World) -> list[tuple[str, str, Any]]:
    """What the audit log says about bookings: who, what, which changes."""
    async with world.api.db.engine.connect() as conn:
        rows = await conn.execute(
            text(
                "SELECT actor_type, action, changes FROM audit_logs"
                " WHERE entity_type = 'booking' ORDER BY id"
            )
        )
        return [(row[0], row[1], row[2]) for row in rows]


def job(world: World) -> Context:
    """What the worker gives its jobs."""
    api = world.api
    found = {"db": api.db, "outbox_deps": api.deps, "payment_provider": api.provider}
    return cast("Context", found)


def news(booking: dict[str, Any], payment_id: str, outcome: str, **changes: Any) -> dict[str, Any]:
    """What the provider would say about a payment."""
    return {
        "id": f"evt_{uuid4().hex}",
        "paymentId": payment_id,
        "reference": f"MOCK-{payment_id}",
        "outcome": outcome,
        "amount": booking["total"]["amount"],
        "currency": booking["total"]["currency"],
    } | changes


async def webhook(
    world: World,
    message: dict[str, Any] | bytes,
    *,
    signature: str | None = None,
    provider: str = "mock",
) -> httpx.Response:
    """A call as the provider makes it: signed, and without our service token."""
    api = world.api
    body = message if isinstance(message, bytes) else json.dumps(message).encode()
    secret = api.settings.payment_webhook_secret.get_secret_value()
    if signature is None:
        signature = sign(secret, body, api.clock.now())
    request = api.client.build_request(
        "POST",
        f"/api/v1/payments/webhooks/{provider}",
        content=body,
        headers={"X-Mock-Signature": signature, "Content-Type": "application/json"},
    )
    del request.headers["X-BFF-Key"]
    return await api.client.send(request)


async def rows(world: World, query: str, **values: Any) -> list[dict[str, Any]]:
    async with world.api.db.engine.connect() as conn:
        return [dict(row) for row in (await conn.execute(text(query), values)).mappings()]
