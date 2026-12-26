"""Several people, or one impatient person, at the same moment."""

import asyncio
from uuid import uuid4

from sqlalchemy import text

from tests.integration.booking_world import Traveller, Trip, another_traveller, seats
from tests.integration.content_world import World


async def test_no_seat_is_sold_twice(world: World, trip: Trip) -> None:
    people = [await another_traveller(world.api, f"visitor{n}") for n in range(6)]
    quotes = [await person.quote(trip, 3) for person in people]  # 18 people want 8 seats
    answers = await asyncio.gather(
        *(person.send_booking(quote) for person, quote in zip(people, quotes, strict=True))
    )
    assert sorted(answer.status_code for answer in answers) == [201, 201, 409, 409, 409, 409]
    refused = {answer.json()["code"] for answer in answers if answer.status_code == 409}
    assert refused == {"not_enough_seats"}
    assert await seats(world, trip.date["id"]) == (6, 0)


async def test_ten_clicks_make_one_booking(world: World, trip: Trip, traveller: Traveller) -> None:
    quote, key = await traveller.quote(trip), str(uuid4())
    answers = await asyncio.gather(*(traveller.send_booking(quote, key) for _ in range(10)))
    assert {answer.status_code for answer in answers} == {201}
    assert len({answer.json()["id"] for answer in answers}) == 1
    assert await seats(world, trip.date["id"]) == (2, 0)


async def test_one_quote_with_different_keys(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    quote = await traveller.quote(trip)
    answers = await asyncio.gather(*(traveller.send_booking(quote) for _ in range(5)))
    assert sorted(answer.status_code for answer in answers) == [201, 409, 409, 409, 409]
    assert await seats(world, trip.date["id"]) == (2, 0)


async def test_the_limit_of_three_holds_at_the_same_moment(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    quotes = [await traveller.quote(trip, 2) for _ in range(5)]
    await_all = (traveller.send_booking(quote) for quote in quotes)
    answers = await asyncio.gather(*await_all)
    assert sorted(answer.status_code for answer in answers) == [201, 201, 201, 429, 429]
    assert await seats(world, trip.date["id"]) == (6, 0)


async def test_an_ended_hold_is_released_once(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    booking = await traveller.book(trip, 3)
    await traveller.wait(minutes=30)
    path = f"bookings/{booking['bookingNumber']}"
    answers = await asyncio.gather(
        *(traveller.call("GET", path) for _ in range(5)),
        *(traveller.ask_price(trip) for _ in range(5)),
    )
    assert {answer.status_code for answer in answers} == {200, 201}
    assert await seats(world, trip.date["id"]) == (0, 0)
    async with world.api.db.engine.connect() as conn:
        entries = await conn.scalar(
            text("SELECT count(*) FROM audit_logs WHERE action = 'booking.expire'")
        )
    assert entries == 1
