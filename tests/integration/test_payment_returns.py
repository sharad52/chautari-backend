"""The way back from the provider proves nothing (PY-03); asking the provider does."""

import asyncio
from typing import Any

import pytest
from sqlalchemy import text

from app.modules.bookings import settle
from app.modules.bookings.jobs import expire_bookings
from app.modules.bookings.provider import Event
from tests.integration.booking_world import (
    Traveller,
    Trip,
    job,
    make_trip,
    news,
    rows,
    seats,
    webhook,
)
from tests.integration.content_data import problem
from tests.integration.content_world import World


async def come_back(world: World, payment_id: str, body: Any, ip: str = "203.0.113.9") -> Any:
    return await world.api.client.post(
        f"/api/v1/payments/{payment_id}/return", json=body, headers={"X-Client-IP": ip}
    )


async def test_a_return_proves_nothing(world: World, trip: Trip, traveller: Traveller) -> None:
    booking = await traveller.book(trip)
    started = await traveller.pay(booking)
    params = {"status": "paid", "amount": "250000", "odd": "a\u0000b"}
    back = await come_back(world, started["paymentId"], params)
    assert back.status_code == 200, back.text
    assert back.json() == {
        "id": started["paymentId"],
        "status": "initiated",
        "amount": booking["total"],
        "verifiedAt": None,
        "failureCode": None,
    }
    assert (await traveller.read(booking["bookingNumber"]))["status"] == "pending_payment"
    assert world.api.provider.looked_up == [f"MOCK-{started['paymentId']}"]
    (row,) = await rows(world, "SELECT return_params FROM payments")
    assert row["return_params"] == {"status": "paid", "amount": "250000", "odd": "ab"}


async def test_what_a_return_may_carry(world: World, trip: Trip, traveller: Traveller) -> None:
    started = await traveller.pay(await traveller.book(trip))
    path = started["paymentId"]
    good = [{}, {str(n): "x" * 500 for n in range(20)}, {"k" * 200: "x"}]
    bad = [{str(n): "x" for n in range(21)}, {"a": "x" * 501}, {"a": 1}, [], {"k" * 501: "x"}]
    assert [(await come_back(world, path, body)).status_code for body in good] == [200] * 3
    assert [(await come_back(world, path, body)).status_code for body in bad] == [422] * 5


async def test_an_unknown_payment(world: World) -> None:
    for payment_id in ("01900000-0000-7000-8000-000000000000", "nonsense"):
        assert problem(await come_back(world, payment_id, {})) == (404, "not_found", [])


async def test_sixty_returns_an_hour(world: World) -> None:
    unknown = "01900000-0000-7000-8000-000000000000"
    for _ in range(60):
        assert (await come_back(world, unknown, {})).status_code == 404
    assert problem(await come_back(world, unknown, {}))[:2] == (429, "rate_limited")
    assert (await come_back(world, unknown, {}, ip="198.51.100.7")).status_code == 404


async def test_a_lookup_settles_the_payment(world: World, trip: Trip, traveller: Traveller) -> None:
    booking = await traveller.book(trip, 3)
    started = await traveller.pay(booking)
    message = news(booking, started["paymentId"], "paid")
    world.api.provider.found = Event.model_validate(message)
    back = await come_back(world, started["paymentId"], {})
    assert back.json()["status"] == "succeeded"
    assert (await traveller.read(booking["bookingNumber"]))["status"] == "pending_confirmation"
    assert await seats(world, trip.date["id"]) == (0, 3)
    await webhook(world, message)  # comes later, and changes nothing
    assert await seats(world, trip.date["id"]) == (0, 3)
    await come_back(world, started["paymentId"], {})
    assert len(world.api.provider.looked_up) == 1  # nothing left to ask


async def test_an_answer_about_another_payment(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    other = await traveller.book(trip, 3)
    others = await traveller.pay(other)
    booking = await traveller.book(trip, 3)
    started = await traveller.pay(booking)
    world.api.provider.found = Event.model_validate(news(other, others["paymentId"], "paid"))
    assert (await come_back(world, started["paymentId"], {})).json()["status"] == "initiated"
    assert await seats(world, trip.date["id"]) == (6, 0)


async def test_the_provider_does_not_answer(world: World, trip: Trip, traveller: Traveller) -> None:
    started = await traveller.pay(await traveller.book(trip))
    world.api.provider.fault = RuntimeError("down")
    back = await come_back(world, started["paymentId"], {})
    assert (back.status_code, back.json()["status"]) == (200, "initiated")


@pytest.mark.parametrize("state", ["initiated", "pending"])
async def test_the_worker_asks_before_it_gives_seats_away(
    world: World, trip: Trip, traveller: Traveller, state: str
) -> None:
    booking = await traveller.book(trip, 3)
    started = await traveller.pay(booking)
    if state == "pending":
        await webhook(world, news(booking, started["paymentId"], "pending"))
    paid = news(booking, started["paymentId"], "paid")
    world.api.provider.found = Event.model_validate(paid)
    await traveller.wait(minutes=30)
    assert await expire_bookings(job(world)) == 0
    assert (await traveller.read(booking["bookingNumber"]))["status"] == "pending_confirmation"
    assert await seats(world, trip.date["id"]) == (0, 3)


async def test_a_provider_that_is_down_does_not_keep_seats(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    other = await make_trip(world)
    await traveller.pay(await traveller.book(trip, 3))
    await traveller.pay(await traveller.book(other, 3))
    world.api.provider.fault = RuntimeError("down")
    await traveller.wait(minutes=30)
    assert await expire_bookings(job(world)) == 2
    assert len(world.api.provider.looked_up) == 1  # no use asking again in this run
    assert await seats(world, trip.date["id"]) == (0, 0)


ROUNDS = 50
RESET = (
    "UPDATE departures SET seats_held = 3, seats_booked = 0 WHERE id = :date",
    "UPDATE bookings SET status = 'pending_payment', paid_amount = 0,"
    " hold_expires_at = :ended WHERE id = :booking",
    "UPDATE payments SET status = 'initiated', verified_at = NULL, failure_code = NULL",
)


async def test_paid_in_the_moment_the_hold_ends(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    """Paid with seats, or expired with a refund: never anything in between."""
    booking = await traveller.book(trip, 3)
    started = await traveller.pay(booking)
    seen = set()
    for round_ in range(ROUNDS):
        await reset(world, trip.date["id"], booking["id"])
        paid = webhook(world, news(booking, started["paymentId"], "paid"))
        both = (paid, expire_bookings(job(world)))
        await asyncio.gather(*(both if round_ % 2 else reversed(both)))
        (row,) = await rows(world, "SELECT status, paid_amount FROM bookings")
        (event,) = await rows(
            world, "SELECT result FROM payment_events ORDER BY received_at DESC, id DESC LIMIT 1"
        )
        found = (row["status"], event["result"], await seats(world, trip.date["id"]))
        assert found in {
            ("pending_confirmation", "applied", (0, 3)),
            ("expired", "refund_needed", (0, 0)),
        }
        seen.add(found[0])
    assert seen  # which of the two wins is up to the database


async def reset(world: World, date_id: str, booking_id: str) -> None:
    values = {"date": date_id, "booking": booking_id, "ended": world.api.clock.now()}
    async with world.api.db.engine.begin() as conn:
        for statement in RESET:
            wanted = {name: value for name, value in values.items() if f":{name}" in statement}
            await conn.execute(text(statement), wanted)


async def test_a_lookup_that_takes_too_long(
    world: World, trip: Trip, traveller: Traveller, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(settle, "LOOKUP_TIMEOUT_S", 0.1)
    started = await traveller.pay(await traveller.book(trip))

    async def never(reference: str) -> None:
        await asyncio.Event().wait()

    monkeypatch.setattr(world.api.provider, "lookup", never)
    assert (await come_back(world, started["paymentId"], {})).status_code == 200
