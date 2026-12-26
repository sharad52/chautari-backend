"""POST and GET /bookings: a booking keeps its price and holds its seats."""

import re
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import event, text

from app.core.dates import nepal_date
from app.modules.bookings import numbers
from tests.integration.booking_world import (
    LEAD,
    Traveller,
    Trip,
    another_traveller,
    make_trip,
    seats,
    set_date,
)
from tests.integration.content_data import problem
from tests.integration.content_world import World


async def test_a_booking_holds_its_seats(world: World, trip: Trip, traveller: Traveller) -> None:
    quote = await traveller.quote(trip, 3)
    made = await traveller.send_booking(quote, note="  Two of us are vegetarian.\r\nThanks  ")
    assert made.status_code == 201, made.text
    booking = made.json()
    now = world.api.clock.now()
    assert re.fullmatch(r"HST-[A-HJ-NP-Z2-9]{6}", booking["bookingNumber"])
    assert datetime.fromisoformat(booking["createdAt"]) == now
    held_until = datetime.fromisoformat(booking["holdExpiresAt"])
    assert held_until == datetime.fromisoformat(quote["expiresAt"]) + timedelta(minutes=15)
    assert booking == {
        "id": booking["id"],
        "bookingNumber": booking["bookingNumber"],
        "packageId": trip.package["id"],
        "departureId": trip.date["id"],
        "snapshot": {
            "packageSlug": trip.package["slug"],
            "packageTitle": trip.package["title"],
            "departureDate": trip.date["startDate"],
            "pricePerPerson": {"amount": 125_000, "currency": "USD"},
        },
        "people": 3,
        "leadTraveller": LEAD,
        "note": "Two of us are vegetarian.\nThanks",
        "total": {"amount": 375_000, "currency": "USD"},
        "amountPaid": {"amount": 0, "currency": "USD"},
        "status": "pending_payment",
        "holdExpiresAt": booking["holdExpiresAt"],
        "payments": [],
        "createdAt": booking["createdAt"],
        "updatedAt": booking["createdAt"],
        "version": 1,
    }
    assert await seats(world, trip.date["id"]) == (3, 0)
    assert await traveller.read(booking["bookingNumber"]) == booking


async def test_the_quoted_price_counts(world: World, trip: Trip, traveller: Traveller) -> None:
    quote = await traveller.quote(trip)
    changed = await world.change(
        "packages", trip.package, pricePerPerson={"amount": 1, "currency": "NPR"}, title="Other"
    )
    assert changed.status_code == 200, changed.text
    booking = (await traveller.send_booking(quote)).json()
    assert booking["total"] == {"amount": 250_000, "currency": "USD"}
    assert booking["snapshot"]["packageTitle"] == "Other"  # the title of the day it was booked


async def test_a_quote_works_once_and_for_15_minutes(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    quote = await traveller.quote(trip)
    assert (await traveller.send_booking(quote)).status_code == 201
    assert problem(await traveller.send_booking(quote))[:2] == (409, "quote_expired")

    late = await traveller.quote(trip)
    await traveller.wait(minutes=15)
    assert problem(await traveller.send_booking(late))[:2] == (409, "quote_expired")
    assert await seats(world, trip.date["id"]) == (2, 0)


async def test_quotes_of_others_and_unknown_ones(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    other = await another_traveller(world.api, "bina")
    theirs = await traveller.send_booking(await other.quote(trip))
    unknown = await traveller.send_booking({"id": str(uuid4())})
    assert problem(theirs) == problem(unknown) == (404, "not_found", [])


async def test_what_changed_since_the_quote(world: World, trip: Trip, traveller: Traveller) -> None:
    quote = await traveller.quote(trip)
    date = trip.date["id"]
    for columns, code in (
        ({"seats_booked": 8}, "sold_out"),
        ({"seats_booked": 7}, "not_enough_seats"),
        ({"seats_booked": 0, "status": "closed"}, "sold_out"),
        ({"status": "cancelled"}, "departure_cancelled"),
    ):
        await set_date(world, date, **columns)
        assert problem(await traveller.send_booking(quote))[:2] == (409, code)
    await set_date(world, date, status="open")
    await world.act("packages", trip.package, "unpublish")
    assert problem(await traveller.send_booking(quote))[:2] == (404, "not_found")
    assert await seats(world, date) == (0, 0)


@pytest.mark.parametrize(
    ("change", "path"),
    [
        ({"total": {"amount": 1, "currency": "NPR"}}, "total"),
        ({"price": 1}, "price"),
        ({"amount": 1}, "amount"),
        ({"visitorId": str(uuid4())}, "visitorId"),
        ({"status": "confirmed"}, "status"),
        ({"people": 1}, "people"),
        ({"note": "x" * 1001}, "note"),
        ({"leadTraveller": LEAD | {"passport": "123"}}, "leadTraveller.passport"),
        ({"leadTraveller": LEAD | {"fullName": "A"}}, "leadTraveller.fullName"),
        ({"leadTraveller": LEAD | {"email": "asha"}}, "leadTraveller.email"),
        ({"leadTraveller": LEAD | {"phone": "9800000000"}}, "leadTraveller.phone"),
        ({"leadTraveller": LEAD | {"country": "np"}}, "leadTraveller.country"),
    ],
)
async def test_what_a_booking_may_say(
    trip: Trip, traveller: Traveller, change: dict[str, Any], path: str
) -> None:
    refused = await traveller.send_booking(await traveller.quote(trip), **change)
    assert problem(refused) == (422, "validation", [path])


async def test_a_note_keeps_what_people_write(trip: Trip, traveller: Traveller) -> None:
    note = "Namaste \u202bनमस्ते\u202c <3 arriving at <Kathmandu>\x00\n5 < 6"
    booking = await traveller.book(trip, note=note)
    assert booking["note"] == "Namaste नमस्ते <3 arriving at <Kathmandu>\n5 < 6"
    assert "note" not in await traveller.book(trip, note="   ")


async def test_the_same_key_gives_the_same_booking(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    quote, key = await traveller.quote(trip), str(uuid4())
    first = await traveller.send_booking(quote, key)
    again = await traveller.send_booking(quote, key)
    assert (first.status_code, again.status_code) == (201, 201)
    assert first.json() == again.json()
    assert await seats(world, trip.date["id"]) == (2, 0)

    other_note = await traveller.send_booking(quote, key, note="More")
    assert problem(other_note)[:2] == (409, "idempotency_mismatch")
    other_quote = await traveller.send_booking(await traveller.quote(trip), key)
    assert problem(other_quote)[:2] == (409, "idempotency_mismatch")

    friend = await another_traveller(world.api, "bina")
    theirs = await friend.send_booking(await friend.quote(trip), key)
    assert theirs.status_code == 201
    assert theirs.json()["id"] != first.json()["id"]


async def test_a_failed_attempt_can_be_repeated(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    quote, key = await traveller.quote(trip), str(uuid4())
    await set_date(world, trip.date["id"], status="closed")
    assert (await traveller.send_booking(quote, key)).status_code == 409
    await set_date(world, trip.date["id"], status="open")
    assert (await traveller.send_booking(quote, key)).status_code == 201


async def test_a_key_is_forgotten_after_a_day(trip: Trip, traveller: Traveller) -> None:
    key = str(uuid4())
    first = await traveller.send_booking(await traveller.quote(trip), key)
    await traveller.wait(hours=24)
    second = await traveller.send_booking(await traveller.quote(trip), key)
    assert second.status_code == 201
    assert second.json()["id"] != first.json()["id"]


async def test_the_key_is_needed(trip: Trip, traveller: Traveller) -> None:
    body = {"quoteId": (await traveller.quote(trip))["id"], "leadTraveller": LEAD}
    assert problem(await traveller.call("POST", "bookings", body))[:2] == (422, "validation")
    refused = await traveller.call("POST", "bookings", body, key="again")
    assert problem(refused) == (422, "validation", ["Idempotency-Key"])


async def test_three_unpaid_bookings_at_a_time(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    first = await traveller.book(trip, 2)
    await traveller.wait(minutes=5)
    for _ in range(2):
        await traveller.book(trip, 2)
    refused = await traveller.send_booking(await traveller.quote(trip))
    assert problem(refused)[:2] == (429, "rate_limited")
    # Until the first of them lets go: 30 minutes after it was made, 5 of them gone.
    assert refused.headers["Retry-After"] == "1500"
    assert await seats(world, trip.date["id"]) == (6, 0)

    await traveller.wait(seconds=1500)
    assert (await traveller.send_booking(await traveller.quote(trip))).status_code == 201
    assert (await traveller.read(first["bookingNumber"]))["status"] == "expired"


async def test_ten_bookings_an_hour(world: World, trip: Trip, traveller: Traveller) -> None:
    quote, key = await traveller.quote(trip), str(uuid4())
    for _ in range(10):
        assert (await traveller.send_booking(quote, key)).status_code == 201
    assert problem(await traveller.send_booking(quote, key))[:2] == (429, "rate_limited")


async def test_an_ended_hold_frees_the_seats_without_the_worker(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    first = await traveller.book(trip, 8)
    friend = await another_traveller(world.api, "bina")
    assert problem(await friend.ask_price(trip))[:2] == (409, "sold_out")
    await friend.wait(minutes=30)
    second = await friend.book(trip, 8)
    assert await seats(world, trip.date["id"]) == (8, 0)
    await traveller.wait()
    mine = await traveller.read(first["bookingNumber"])
    assert (mine["status"], mine["version"]) == ("expired", 2)
    assert "holdExpiresAt" not in mine
    assert second["status"] == "pending_payment"


async def test_a_taken_number_is_not_used_again(
    trip: Trip, traveller: Traveller, monkeypatch: pytest.MonkeyPatch
) -> None:
    drawn = iter(["HST-AAAAAA", "HST-AAAAAA", "HST-BBBBBB"])
    monkeypatch.setattr(numbers, "new_number", lambda: next(drawn))
    assert (await traveller.book(trip))["bookingNumber"] == "HST-AAAAAA"
    assert (await traveller.book(trip))["bookingNumber"] == "HST-BBBBBB"


def test_numbers_use_every_allowed_character() -> None:
    drawn = "".join(numbers.new_number().removeprefix("HST-") for _ in range(2000))
    assert set(drawn) == set("ABCDEFGHJKLMNPQRSTUVWXYZ23456789")


async def test_only_your_own_bookings(world: World, trip: Trip, traveller: Traveller) -> None:
    mine = await traveller.book(trip)
    other = await another_traveller(world.api, "bina")
    theirs = await other.call("GET", f"bookings/{mine['bookingNumber']}")
    unknown = await other.call("GET", "bookings/HST-222222")
    malformed = await other.call("GET", "bookings/hst-1")
    assert problem(theirs) == problem(unknown) == problem(malformed) == (404, "not_found", [])
    assert (await other.call("GET", "bookings")).json()["items"] == []
    assert (await world.api.client.get("/api/v1/bookings")).status_code == 401


async def test_the_list(world: World, trip: Trip, traveller: Traveller) -> None:
    today = nepal_date(world.api.clock.now())
    dates = []
    for offset in (40, 20, 30):
        other = await make_trip(world, startDate=(today + timedelta(days=offset)).isoformat())
        dates.append(other.date["startDate"])
        await traveller.book(other)
        await traveller.wait(minutes=1)

    async def listed(**params: Any) -> list[str]:
        found = await traveller.call("GET", "bookings", **params)
        assert found.status_code == 200, found.text
        return [item["snapshot"]["departureDate"] for item in found.json()["items"]]

    assert await listed() == dates[::-1]
    assert await listed(sort="departureDate") == sorted(dates)
    page = (await traveller.call("GET", "bookings", page=2, pageSize=2)).json()
    assert (page["page"], page["pageSize"], page["total"], page["totalPages"]) == (2, 2, 3, 2)
    assert len(page["items"]) == 1
    assert (await traveller.call("GET", "bookings", sort="people")).status_code == 422
    assert (await traveller.call("GET", "bookings", pageSize=101)).status_code == 422


async def test_the_list_asks_the_database_the_same_for_more_bookings(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    engine = world.api.client._transport.app.state.db.engine.sync_engine  # type: ignore[attr-defined]
    asked: list[str] = []

    def count(_c: Any, _u: Any, statement: str, *_: Any) -> None:
        asked.append(statement)

    async def queries() -> int:
        asked.clear()
        event.listen(engine, "before_cursor_execute", count)
        try:
            await traveller.call("GET", "bookings")
        finally:
            event.remove(engine, "before_cursor_execute", count)
        return len(asked)

    await traveller.book(trip)
    few = await queries()
    assert few > 0
    await traveller.book(trip)
    await traveller.book(trip)
    assert await queries() == few


async def test_a_booked_date_cannot_be_deleted(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    await traveller.quote(trip)
    await traveller.book(trip)
    async with world.api.db.engine.begin() as conn:
        await conn.execute(text("UPDATE bookings SET status = 'expired', hold_expires_at = NULL"))
    await set_date(world, trip.date["id"], seats_held=0)
    path = f"departures/{trip.date['id']}"
    await world.api.confirm_password()
    assert problem(await world.call("DELETE", path))[:2] == (409, "in_use")
    async with world.api.db.engine.begin() as conn:
        await conn.execute(text("DELETE FROM bookings"))
    assert (await world.call("DELETE", path)).status_code == 204  # only prices were asked
