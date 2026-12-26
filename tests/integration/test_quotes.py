"""POST /bookings/quote: the price of a trip, worked out here and kept for 15 minutes."""

from datetime import datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.core.ids import new_id
from tests.integration.booking_world import Traveller, Trip, seats, set_date
from tests.integration.content_data import problem
from tests.integration.content_world import World


async def test_the_price_comes_from_the_package(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    quote = await traveller.quote(trip, 3)
    assert quote == {
        "id": quote["id"],
        "packageId": trip.package["id"],
        "departureId": trip.date["id"],
        "people": 3,
        "pricePerPerson": {"amount": 125_000, "currency": "USD"},
        "total": {"amount": 375_000, "currency": "USD"},
        "expiresAt": quote["expiresAt"],
    }
    expires = datetime.fromisoformat(quote["expiresAt"])
    assert expires == world.api.clock.now() + timedelta(minutes=15)
    assert await seats(world, trip.date["id"]) == (0, 0)  # a price holds nothing


async def test_the_largest_total_fits(world: World, trip: Trip, traveller: Traveller) -> None:
    async with world.api.db.engine.begin() as conn:
        await conn.execute(
            text(
                "UPDATE packages SET price_amount = 100000000, price_currency = 'NPR',"
                " group_max = 30"
            )
        )
    await set_date(world, trip.date["id"], seats_total=30)
    quote = await traveller.quote(trip, 30)
    assert quote["total"] == {"amount": 3_000_000_000, "currency": "NPR"}


@pytest.mark.parametrize(
    "field", ["price", "total", "amount", "currency", "visitorId", "status", "pricePerPerson"]
)
async def test_nobody_names_their_own_price(trip: Trip, traveller: Traveller, field: str) -> None:
    refused = await traveller.ask_price(trip, **{field: 1})
    assert problem(refused) == (422, "validation", [field])


@pytest.mark.parametrize("people", [0, 31, 1.5, "2", None, True])
async def test_people_is_a_number_from_1_to_30(
    trip: Trip, traveller: Traveller, people: Any
) -> None:
    refused = await traveller.ask_price(trip, people=people)
    assert problem(refused) == (422, "validation", ["people"])


async def test_what_cannot_be_booked_gets_no_price(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    unknown = Trip(trip.package | {"id": str(new_id())}, trip.date)
    assert problem(await traveller.ask_price(unknown))[:2] == (404, "not_found")
    assert problem(await traveller.ask_price(trip, people=9))[:2] == (409, "not_enough_seats")
    small = await traveller.ask_price(trip, people=1)
    assert problem(small) == (422, "validation", ["people"])
    assert small.json()["fields"][0]["code"] == "below_group_minimum"
    await set_date(world, trip.date["id"], status="cancelled")
    assert problem(await traveller.ask_price(trip))[:2] == (409, "departure_cancelled")
    await world.act("packages", trip.package, "unpublish")
    assert problem(await traveller.ask_price(trip))[:2] == (404, "not_found")


async def test_only_signed_in_visitors_ask(world: World, trip: Trip) -> None:
    body = {"packageId": trip.package["id"], "departureId": trip.date["id"], "people": 2}
    path = "/api/v1/bookings/quote"
    assert (await world.api.client.post(path, json=body)).status_code == 401
    refused = await world.api.client.post(path, json=body, headers=world.admin.auth)
    assert refused.status_code == 403


async def test_thirty_prices_an_hour(trip: Trip, traveller: Traveller) -> None:
    for _ in range(30):
        assert (await traveller.ask_price(trip)).status_code == 201
    refused = await traveller.ask_price(trip)
    assert problem(refused)[:2] == (429, "rate_limited")
    assert int(refused.headers["Retry-After"]) == refused.json()["retryAfter"] > 3500


async def test_the_database_refuses_a_wrong_sum(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    await traveller.quote(trip)
    for change in ("total_amount = 1", "people = 0", "price_currency = 'EUR'"):
        with pytest.raises(IntegrityError):
            async with world.api.db.engine.begin() as conn:
                await conn.execute(text(f"UPDATE quotes SET {change}"))  # noqa: S608
