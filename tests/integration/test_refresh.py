"""The public pages show seats: the frontend is asked to make them again (CI-10)."""

import json
from collections.abc import Callable

import httpx
import pytest
from pydantic import SecretStr

from app.core.outbox import drain_outbox
from app.core.signing import is_signed
from app.modules.bookings import refresh
from tests.integration.booking_world import Traveller, Trip, news, rows, webhook
from tests.integration.content_world import World

URL, SECRET = "https://site.example/api/revalidate", "r" * 40
Answer = Callable[[httpx.Request], httpx.Response]


async def waiting(world: World) -> int:
    query = (
        "SELECT count(*) AS n FROM outbox_messages"
        " WHERE kind = 'booking.refresh_pages' AND processed_at IS NULL"
    )
    return int((await rows(world, query))[0]["n"])


def frontend(world: World, monkeypatch: pytest.MonkeyPatch, answer: Answer) -> None:
    """A frontend that answers like this, at the address in the settings."""
    values = {"revalidate_url": URL, "revalidate_secret": SecretStr(SECRET)}
    monkeypatch.setattr(world.api.deps, "settings", world.api.settings.model_copy(update=values))
    transport = httpx.MockTransport(answer)
    monkeypatch.setattr(refresh, "new_client", lambda: httpx.AsyncClient(transport=transport))


async def test_a_signed_call_with_addresses_only(
    world: World, trip: Trip, traveller: Traveller, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[httpx.Request] = []

    def answer(request: httpx.Request) -> httpx.Response:
        calls.append(request)
        return httpx.Response(200)

    frontend(world, monkeypatch, answer)
    await traveller.book(trip)
    await drain_outbox(world.api.db, world.api.deps)
    (call,) = calls
    assert (call.method, str(call.url)) == ("POST", URL)
    (slugs,) = await rows(
        world,
        "SELECT p.slug AS package, d.slug AS destination FROM packages p"
        " JOIN destinations d ON d.id = p.destination_id JOIN departures x ON x.package_id = p.id"
        " WHERE x.id = :id",
        id=trip.date["id"],
    )
    paths = [f"/packages/{slugs['package']}", f"/destinations/{slugs['destination']}"]
    assert json.loads(call.content) == {"paths": paths}
    now = world.api.clock.now()
    assert is_signed(SECRET, call.headers["x-signature"], call.content, now)
    assert await waiting(world) == 0


async def test_when_the_seats_left_change(world: World, trip: Trip, traveller: Traveller) -> None:
    booking = await traveller.book(trip)
    assert await waiting(world) == 1
    await traveller.call("POST", f"bookings/{booking['bookingNumber']}/cancel")
    assert await waiting(world) == 2
    second = await traveller.book(trip)
    assert await waiting(world) == 3
    started = await traveller.pay(second)
    await webhook(world, news(second, started["paymentId"], "paid"))
    assert await waiting(world) == 3  # from held to booked: as many are left as before
    third = await traveller.book(trip)
    await traveller.wait(minutes=30)
    await traveller.read(third["bookingNumber"])
    assert await waiting(world) == 5


async def test_switched_off_without_an_address(
    world: World, trip: Trip, traveller: Traveller, monkeypatch: pytest.MonkeyPatch
) -> None:
    def no_client() -> httpx.AsyncClient:
        raise AssertionError

    monkeypatch.setattr(refresh, "new_client", no_client)
    await traveller.book(trip)
    await drain_outbox(world.api.db, world.api.deps)
    assert await waiting(world) == 0


async def test_a_frontend_that_is_down(
    world: World, trip: Trip, traveller: Traveller, monkeypatch: pytest.MonkeyPatch
) -> None:
    answers = [httpx.Response(500), httpx.Response(302, headers={"location": "https://x"})]
    frontend(world, monkeypatch, lambda _: answers.pop(0) if answers else httpx.Response(204))
    booking = await traveller.book(trip)
    for minutes in (1, 2):
        await drain_outbox(world.api.db, world.api.deps)
        assert await waiting(world) == 1
        world.api.clock.advance(minutes=minutes)
    assert (await traveller.read(booking["bookingNumber"]))["status"] == "pending_payment"
    await drain_outbox(world.api.db, world.api.deps)
    assert await waiting(world) == 0
