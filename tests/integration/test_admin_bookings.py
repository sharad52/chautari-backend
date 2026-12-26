"""/admin/bookings: reading them."""

from typing import Any
from uuid import uuid4

import pytest

from tests.integration.booking_world import (
    LEAD,
    Traveller,
    Trip,
    another_traveller,
    counted_queries,
    day,
    end_holds,
    force_status,
    make_trip,
    rows,
    seats,
)
from tests.integration.content_world import World

MOVES = {
    "pending_payment": [],
    "pending_confirmation": ["confirmed", "declined"],
    "confirmed": ["cancelled"],
    "cancellation_requested": ["cancelled", "confirmed"],
    "cancelled": [],
    "declined": [],
    "expired": [],
}


async def listed(world: World, **params: Any) -> list[str]:
    found = await world.call("GET", "bookings", **params)
    assert found.status_code == 200, found.text
    page = found.json()
    assert page["total"] == len(page["items"])
    return [item["bookingNumber"] for item in page["items"]]


async def test_a_booking_has_the_visitor_and_what_can_be_decided(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    made = await traveller.book(trip, 3)
    await traveller.pay(made)
    shown = await world.call("GET", f"bookings/{made['id']}")
    assert shown.status_code == 200, shown.text
    (owner,) = await rows(world, "SELECT visitor_id FROM bookings")
    own = await traveller.read(made["bookingNumber"])
    assert shown.json() == own | {
        "visitorId": str(owner["visitor_id"]),
        "allowedTransitions": [],
    }
    assert len(shown.json()["payments"]) == 1
    page = (await world.call("GET", "bookings")).json()
    assert page["items"] == [shown.json()]
    assert (page["page"], page["pageSize"], page["total"], page["totalPages"]) == (1, 20, 1, 1)


@pytest.mark.parametrize("status", MOVES)
async def test_the_allowed_moves(
    world: World, trip: Trip, traveller: Traveller, status: str
) -> None:
    made = await traveller.book(trip)
    await force_status(world, made["id"], status)
    shown = (await world.call("GET", f"bookings/{made['id']}")).json()
    assert (shown["status"], sorted(shown["allowedTransitions"])) == (status, MOVES[status])
    assert await listed(world, status=status) == [made["bookingNumber"]]
    for other in MOVES.keys() - {status}:
        assert await listed(world, status=other) == []


async def test_filters_search_and_order(world: World, trip: Trip, traveller: Traveller) -> None:
    later = await make_trip(world, startDate=day(world, 60))
    first = (await traveller.book(later))["bookingNumber"]
    world.api.clock.advance(seconds=1)
    lead = LEAD | {"fullName": "Björn 100%_O'Neil", "email": "bjorn.o@example.org"}
    second = (await traveller.book(trip, leadTraveller=lead))["bookingNumber"]

    assert await listed(world) == [second, first]
    assert await listed(world, sort="departureDate") == [second, first]
    world.api.clock.advance(seconds=1)
    third = (await traveller.book(later))["bookingNumber"]
    assert await listed(world) == [third, second, first]
    assert await listed(world, sort="departureDate") == [second, first, third]

    assert await listed(world, packageId=trip.package["id"]) == [second]
    assert await listed(world, packageId=str(uuid4())) == []
    assert await listed(world, departureFrom=day(world, 60)) == [third, first]
    assert await listed(world, departureTo=day(world, 30)) == [second]
    assert await listed(world, departureFrom=day(world, 31), departureTo=day(world, 59)) == []
    assert await listed(world, packageId=later.package["id"], q=first, status="pending_payment")
    assert await listed(world, packageId=trip.package["id"], q=first) == []

    for q in (second.lower(), second[4:], "BJÖRN", "o'neil björn", "O@EXAMPLE.ORG", "100%_"):
        assert await listed(world, q=q) == [second], q
    assert await listed(world, q="asha") == [third, first]
    for q in ("%", "_"):  # ordinary characters
        assert await listed(world, q=q) == [second], q
    for q in ("%%", "'; --", "\\", "+9779800000000", "x" * 100):
        assert await listed(world, q=q) == [], q


async def test_pages_do_not_overlap(world: World, trip: Trip, traveller: Traveller) -> None:
    """Three made in the same moment, for the same date."""
    made = {(await traveller.book(trip, 2))["id"] for _ in range(3)}
    for sort in ("-createdAt", "departureDate"):
        seen = []
        for page in (1, 2, 3, 4):
            found = await world.call("GET", "bookings", sort=sort, page=page, pageSize=1)
            assert found.json()["total"] == 3
            seen += [item["id"] for item in found.json()["items"]]
        assert len(seen) == 3
        assert set(seen) == made


@pytest.mark.parametrize(
    "params",
    [
        {"sort": "createdAt"},
        {"status": "paid"},
        {"q": ""},
        {"q": "x" * 101},
        {"pageSize": 101},
        {"packageId": "1"},
        {"departureFrom": "soon"},
        {"visitorId": str(uuid4())},
    ],
)
async def test_an_unknown_filter_is_refused(world: World, params: dict[str, Any]) -> None:
    assert (await world.call("GET", "bookings", **params)).status_code == 422


async def test_an_ended_hold_is_shown_as_expired(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    other = await make_trip(world)
    one, two = await traveller.book(trip, 2), await traveller.book(other, 3)
    await end_holds(world)
    shown = (await world.call("GET", f"bookings/{one['id']}")).json()
    assert (shown["status"], "holdExpiresAt" in shown) == ("expired", False)
    assert await listed(world, status="pending_payment") == []
    assert set(await listed(world, status="expired")) == {
        one["bookingNumber"],
        two["bookingNumber"],
    }
    assert shown["allowedTransitions"] == []
    # Looking changes nothing: the worker asks the provider first, the money may be there.
    assert await seats(world, trip.date["id"]) == (2, 0)
    assert await seats(world, other.date["id"]) == (3, 0)
    assert {row["status"] for row in await rows(world, "SELECT status FROM bookings")} == {
        "pending_payment"
    }


async def test_unknown_bookings_and_other_people(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    made = await traveller.book(trip)
    assert (await world.call("GET", f"bookings/{uuid4()}")).status_code == 404
    for path in ("admin/bookings", f"admin/bookings/{made['id']}"):
        assert (await traveller.call("GET", path)).status_code in {401, 403}
        assert (await world.api.client.get(f"/api/v1/{path}")).status_code == 401


async def test_a_longer_list_needs_no_more_queries(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    async def queries() -> int:
        with counted_queries(world) as counted:
            await listed(world)
        return len(counted)

    await traveller.pay(await traveller.book(trip))
    few = await queries()
    assert few > 0
    guest = await another_traveller(world.api, "guest")
    for _ in range(3):
        await guest.pay(await guest.book(trip))
    assert await queries() == few
