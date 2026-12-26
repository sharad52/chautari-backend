"""Cancelling, asking to cancel, holds that end, and deleting the account."""

import asyncio
from typing import Any, cast
from uuid import uuid4

import pytest
from saq.types import Context
from sqlalchemy import text

from app.modules.bookings import holds
from app.modules.bookings.jobs import clean_booking_records, expire_bookings
from tests.integration.booking_world import (
    LEAD,
    Traveller,
    Trip,
    another_traveller,
    audited,
    force_status,
    make_trip,
    seats,
)
from tests.integration.content_data import problem
from tests.integration.content_world import World

STATUSES = [
    "pending_payment",
    "pending_confirmation",
    "confirmed",
    "cancellation_requested",
    "cancelled",
    "declined",
    "expired",
]


def job(world: World) -> Context:
    return cast("Context", {"db": world.api.db, "outbox_deps": world.api.deps})


async def count(world: World, table: str) -> int:
    async with world.api.db.engine.connect() as conn:
        found = await conn.scalar(text(f"SELECT count(*) FROM {table}"))  # noqa: S608
    return int(found or 0)


async def test_cancelling_gives_the_seats_back(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    booking = await traveller.book(trip, 3)
    world.api.clock.advance(minutes=1)
    done = await traveller.call("POST", f"bookings/{booking['bookingNumber']}/cancel")
    assert done.status_code == 200, done.text
    after = done.json()
    assert (after["status"], after["version"]) == ("cancelled", 2)
    assert after["updatedAt"] > booking["updatedAt"]
    assert "holdExpiresAt" not in after
    assert await seats(world, trip.date["id"]) == (0, 0)
    assert await audited(world) == [
        (
            "visitor",
            "booking.cancel",
            [{"path": "status", "from": "pending_payment", "to": "cancelled"}],
        )
    ]


async def test_asking_to_cancel(world: World, trip: Trip, traveller: Traveller) -> None:
    booking = await traveller.book(trip, 3)
    await force_status(world, booking["id"], "confirmed")
    path = f"bookings/{booking['bookingNumber']}/cancellation-request"
    for body, field in (
        ({}, "reason"),
        ({"reason": "x" * 501}, "reason"),
        ({"reason": "Ill", "refund": 1}, "refund"),
    ):
        assert problem(await traveller.call("POST", path, body)) == (422, "validation", [field])
    done = await traveller.call("POST", path, {"reason": " I broke my leg. "})
    assert done.status_code == 200, done.text
    after = done.json()
    assert after["status"] == "cancellation_requested"
    assert after["cancellationRequest"]["reason"] == "I broke my leg."
    assert await seats(world, trip.date["id"]) == (0, 3)  # until the owner decides
    ((actor, action, changes),) = await audited(world)
    assert (actor, action) == ("visitor", "booking.request_cancellation")
    assert "leg" not in str(changes)


@pytest.mark.parametrize("status", STATUSES)
async def test_no_other_change_is_possible(
    world: World, trip: Trip, traveller: Traveller, status: str
) -> None:
    booking = await traveller.book(trip, 3)
    await force_status(world, booking["id"], status)
    before = await traveller.read(booking["bookingNumber"]), await seats(world, trip.date["id"])
    path = f"bookings/{booking['bookingNumber']}"
    if status != "confirmed":
        asked = await traveller.call("POST", f"{path}/cancellation-request", {"reason": "Ill"})
        assert problem(asked)[:2] == (409, "invalid_state")
    if status != "pending_payment":
        assert problem(await traveller.call("POST", f"{path}/cancel"))[:2] == (409, "invalid_state")
    after = await traveller.read(booking["bookingNumber"]), await seats(world, trip.date["id"])
    assert after == before
    assert await audited(world) == []


async def test_others_cannot_cancel(world: World, trip: Trip, traveller: Traveller) -> None:
    booking = await traveller.book(trip)
    other = await another_traveller(world.api, "bina")
    path = f"bookings/{booking['bookingNumber']}"
    theirs = await other.call("POST", f"{path}/cancel")
    asked = await other.call("POST", f"{path}/cancellation-request", {"reason": "Ill"})
    unknown = await other.call("POST", "bookings/HST-222222/cancel")
    assert problem(theirs) == problem(asked) == problem(unknown) == (404, "not_found", [])
    assert (await traveller.read(booking["bookingNumber"]))["status"] == "pending_payment"


async def test_a_hold_that_ended_cannot_be_cancelled(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    booking = await traveller.book(trip)
    await traveller.wait(minutes=30)
    refused = await traveller.call("POST", f"bookings/{booking['bookingNumber']}/cancel")
    assert problem(refused)[:2] == (409, "invalid_state")
    assert (await traveller.read(booking["bookingNumber"]))["status"] == "expired"


async def test_cancelling_many_times_and_expiring_at_once(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    booking = await traveller.book(trip, 3)
    path = f"bookings/{booking['bookingNumber']}/cancel"
    answers = await asyncio.gather(*(traveller.call("POST", path) for _ in range(5)))
    assert sorted(answer.status_code for answer in answers) == [200, 409, 409, 409, 409]
    assert await seats(world, trip.date["id"]) == (0, 0)

    second = await traveller.book(trip, 3)
    await traveller.wait(minutes=30)
    path = f"bookings/{second['bookingNumber']}/cancel"
    await asyncio.gather(
        traveller.call("POST", path), *(expire_bookings(job(world)) for _ in range(3))
    )
    assert await seats(world, trip.date["id"]) == (0, 0)
    assert (await traveller.read(second["bookingNumber"]))["status"] == "expired"
    assert len(await audited(world)) == 2


async def test_the_worker_releases_ended_holds(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    first = await traveller.book(trip, 3)
    await traveller.wait(minutes=1)
    second = await traveller.book(trip, 2)
    assert await expire_bookings(job(world)) == 0
    await traveller.wait(minutes=29)
    assert await expire_bookings(job(world)) == 1
    assert await seats(world, trip.date["id"]) == (2, 0)
    assert await expire_bookings(job(world)) == 0
    assert (await traveller.read(first["bookingNumber"]))["status"] == "expired"
    assert (await traveller.read(second["bookingNumber"]))["status"] == "pending_payment"
    assert await audited(world) == [
        (
            "system",
            "booking.expire",
            [{"path": "status", "from": "pending_payment", "to": "expired"}],
        )
    ]


async def test_one_fault_does_not_stop_the_others(
    world: World, trip: Trip, traveller: Traveller, monkeypatch: pytest.MonkeyPatch
) -> None:
    other = await make_trip(world)
    await traveller.book(trip, 2)
    await traveller.book(other, 2)
    await traveller.wait(minutes=30)
    broken = min(trip.date["id"], other.date["id"])
    release = holds.HoldService.release

    async def faulty(self: holds.HoldService, departure_id: Any) -> int:
        if str(departure_id) == broken:
            raise RuntimeError
        return await release(self, departure_id)

    monkeypatch.setattr(holds.HoldService, "release", faulty)
    assert await expire_bookings(job(world)) == 1
    monkeypatch.undo()
    assert await expire_bookings(job(world)) == 1
    assert await seats(world, trip.date["id"]) == (0, 0)
    assert await seats(world, other.date["id"]) == (0, 0)


async def test_old_keys_and_prices_are_cleaned_up(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    await traveller.quote(trip)
    await traveller.book(trip)  # its quote stays: the booking refers to it
    await clean_booking_records(job(world))
    assert (await count(world, "quotes"), await count(world, "idempotency_keys")) == (2, 1)
    world.api.clock.advance(hours=24, minutes=15)
    await clean_booking_records(job(world))
    assert (await count(world, "quotes"), await count(world, "idempotency_keys")) == (1, 0)
    assert await count(world, "bookings") == 1


async def leave(traveller: Traveller) -> None:
    gone = await traveller.call("DELETE", "auth/me", {"password": traveller.visitor.password})
    assert gone.status_code == 204, gone.text


async def booking_row(world: World, booking_id: str) -> dict[str, Any]:
    async with world.api.db.engine.connect() as conn:
        found = await conn.execute(
            text("SELECT * FROM bookings WHERE id = :id"), {"id": booking_id}
        )
        return dict(found.mappings().one())


async def test_deleting_the_account(world: World, trip: Trip, traveller: Traveller) -> None:
    paid = await traveller.book(trip, 2, note="Vegetarian")
    await force_status(world, paid["id"], "confirmed")
    other = await make_trip(world)
    unpaid = await traveller.book(other, 3, note="Knee trouble")
    await traveller.quote(other)
    await leave(traveller)

    row = await booking_row(world, unpaid["id"])
    assert row["status"] == "cancelled"
    assert await seats(world, other.date["id"]) == (0, 0)
    personal = [LEAD["email"], LEAD["fullName"], LEAD["phone"], "Knee"]
    assert not [value for value in personal if value in str(row)]
    assert row["note"] is None

    kept = await booking_row(world, paid["id"])
    assert (kept["status"], kept["lead_name"]) == ("confirmed", LEAD["fullName"])
    assert (kept["lead_email"], kept["note"]) == (LEAD["email"], "Vegetarian")
    assert await seats(world, trip.date["id"]) == (0, 2)
    assert await count(world, "idempotency_keys") == 0
    assert await count(world, "quotes") == 2  # those of the two bookings


async def test_booking_while_the_account_is_deleted(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    quote, key = await traveller.quote(trip, 3), str(uuid4())
    _, answer = await asyncio.gather(leave(traveller), traveller.send_booking(quote, key))
    assert answer.status_code in {201, 401, 404}
    assert await seats(world, trip.date["id"]) == (0, 0)
    async with world.api.db.engine.connect() as conn:
        left = await conn.scalar(
            text("SELECT count(*) FROM bookings WHERE lead_email = :email"),
            {"email": LEAD["email"]},
        )
    assert left == 0
