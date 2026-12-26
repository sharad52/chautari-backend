"""What the review of bookings found."""

import asyncio
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from uuid import uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from tests.integration.booking_world import (
    LEAD,
    Traveller,
    Trip,
    make_trip,
    rows,
    seats,
    set_date,
)
from tests.integration.content_world import World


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


async def leave(traveller: Traveller) -> int:
    gone = await traveller.call("DELETE", "auth/me", {"password": traveller.visitor.password})
    return gone.status_code


async def test_the_public_pages_do_not_count_ended_holds(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    await set_date(world, trip.date["id"], seats_booked=5)
    slug = trip.package["slug"]

    async def shown() -> tuple[str, int, bool, int]:
        detail = (await world.api.client.get(f"/api/v1/public/packages/{slug}")).json()
        page = (await world.api.client.get("/api/v1/public/packages")).json()
        (date,) = [d for d in detail["departures"] if d["id"] == trip.date["id"]]
        (item,) = [i for i in page["items"] if i["slug"] == slug]
        following = item["nextDeparture"]
        listed = following is not None and following["id"] == trip.date["id"]
        return date["status"], date["seatsLeft"], listed, following["seatsLeft"] if listed else 0

    assert await shown() == ("open", 3, True, 3)
    await traveller.book(trip, 3)
    assert await shown() == ("sold_out", 0, False, 0)
    await traveller.wait(minutes=30)  # and no worker runs
    assert await shown() == ("open", 3, True, 3)
    assert await seats(world, trip.date["id"]) == (3, 5)  # reading changes nothing


async def test_a_booking_that_ends_while_the_account_is_deleted(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    booking = await traveller.book(trip, 3)
    async with holding(world, "departures", trip.date["id"]) as conn:
        leaving = asyncio.create_task(leave(traveller))
        await blocked(world, 1)
        for change in (
            "UPDATE bookings SET status = 'expired', hold_expires_at = NULL WHERE id = :id",
            "UPDATE departures SET seats_held = 0"
            " WHERE id = (SELECT departure_id FROM bookings WHERE id = :id)",
        ):
            await conn.execute(text(change), {"id": booking["id"]})
    assert await leaving == 204
    (row,) = await rows(world, "SELECT status, lead_email FROM bookings")
    assert row["status"] == "expired"
    assert row["lead_email"] != LEAD["email"]
    assert await seats(world, trip.date["id"]) == (0, 0)


async def test_leaving_locks_dates_in_one_order(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    """The date with the higher id has an ended hold, the lower one a running hold."""
    low, high = sorted((trip, await make_trip(world)), key=lambda each: str(each.date["id"]))
    await traveller.book(high, 2)
    await traveller.wait(minutes=20)
    await traveller.book(low, 2)
    await traveller.wait(minutes=10)
    async with holding(world, "departures", low.date["id"]) as conn:
        leaving = asyncio.create_task(leave(traveller))
        await blocked(world, 1)
        free = "SELECT 1 FROM departures WHERE id = :id FOR UPDATE NOWAIT"
        await conn.execute(text(free), {"id": high.date["id"]})  # not taken before the low one
    assert await leaving == 204
    found = await rows(world, "SELECT status FROM bookings ORDER BY created_at")
    assert [row["status"] for row in found] == ["expired", "cancelled"]
    assert await seats(world, low.date["id"]) == await seats(world, high.date["id"]) == (0, 0)


async def test_a_refused_quote_still_releases_ended_holds(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    await traveller.book(trip, 3)
    await traveller.wait(minutes=30)
    refused = await traveller.ask_price(trip, 30)
    assert refused.status_code in {409, 422}
    assert await seats(world, trip.date["id"]) == (0, 0)


@pytest.mark.parametrize("page", [2**31, 10**18, 10**30])
async def test_a_page_far_away_is_empty(
    world: World, trip: Trip, traveller: Traveller, page: int
) -> None:
    await traveller.book(trip)
    client, params = world.api.client, {"page": page, "pageSize": 100}
    for path, headers, total in (
        ("bookings", traveller.visitor.auth, 1),
        ("public/packages", {}, 1),
        ("admin/packages", world.admin.auth, 1),
        ("admin/audit-logs", world.admin.auth, None),
    ):
        found = await client.get(f"/api/v1/{path}", params=params, headers=headers)
        assert (found.status_code, found.json()["items"]) == (200, []), path
        assert found.json()["page"] == page
        assert total is None or found.json()["total"] >= total


async def test_a_repeated_request_shows_that_the_hold_ended(
    trip: Trip, traveller: Traveller
) -> None:
    quote, key = await traveller.quote(trip), str(uuid4())
    assert (await traveller.send_booking(quote, key)).json()["status"] == "pending_payment"
    await traveller.wait(minutes=30)
    again = await traveller.send_booking(quote, key)
    assert (again.status_code, again.json()["status"]) == (201, "expired")


@pytest.mark.parametrize("first", ["booking", "leaving"])
async def test_booking_and_leaving_wait_for_each_other(
    world: World, trip: Trip, traveller: Traveller, first: str
) -> None:
    quote = await traveller.quote(trip, 3)
    starts: dict[str, Callable[[], Awaitable[int]]] = {
        "booking": lambda: status_of(traveller, quote),
        "leaving": lambda: leave(traveller),
    }
    order = [first, *(name for name in starts if name != first)]
    tasks: dict[str, asyncio.Task[int]] = {}
    async with holding(world, "visitors", traveller.visitor.id):
        for count, name in enumerate(order, 1):
            tasks[name] = asyncio.ensure_future(starts[name]())
            await blocked(world, count)
    assert await tasks["leaving"] == 204
    assert await tasks["booking"] == (201 if first == "booking" else 401)
    assert await seats(world, trip.date["id"]) == (0, 0)
    found = await rows(world, "SELECT status, lead_email FROM bookings")
    assert [row["status"] for row in found] == (["cancelled"] if first == "booking" else [])
    assert LEAD["email"] not in str(found)


async def status_of(traveller: Traveller, quote: dict[str, object]) -> int:
    return (await traveller.send_booking(quote, str(uuid4()))).status_code
