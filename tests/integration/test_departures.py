"""Departures: the dates of a package and their seats."""

import asyncio
from datetime import UTC, date, datetime, timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.core.dates import nepal_date
from app.core.ids import new_id
from tests.integration.content_data import audit_entries, problem
from tests.integration.content_world import World

pytestmark = pytest.mark.usefixtures("site")


def test_the_day_changes_at_midnight_in_nepal() -> None:
    assert nepal_date(datetime(2026, 12, 31, 18, 14, tzinfo=UTC)) == date(2026, 12, 31)
    assert nepal_date(datetime(2026, 12, 31, 18, 15, tzinfo=UTC)) == date(2027, 1, 1)


def day(world: World, offset: int) -> str:
    return (nepal_date(world.api.clock.now()) + timedelta(days=offset)).isoformat()


async def create(world: World, package: dict[str, Any], **fields: Any) -> httpx.Response:
    body = {"startDate": day(world, 30), "seatsTotal": 8} | fields
    return await world.call("POST", f"packages/{package['id']}/departures", body)


async def added(world: World, package: dict[str, Any], **fields: Any) -> dict[str, Any]:
    made = await create(world, package, **fields)
    assert made.status_code == 201, made.text
    item: dict[str, Any] = made.json()
    return item


async def change(world: World, item: dict[str, Any], **fields: Any) -> httpx.Response:
    body = {name: item[name] for name in ("startDate", "seatsTotal", "status", "version")}
    return await world.call("PATCH", f"departures/{item['id']}", body | fields)


async def take_seats(world: World, item: dict[str, Any], booked: int, held: int = 0) -> None:
    async with world.api.db.engine.begin() as conn:
        await conn.execute(
            text("UPDATE departures SET seats_booked = :booked, seats_held = :held WHERE id = :id"),
            {"booked": booked, "held": held, "id": item["id"]},
        )


async def test_dates_of_a_package(world: World) -> None:
    package = await world.add("packages")
    later = await added(world, package, startDate=day(world, 60), status="closed")
    first = await added(world, package, startDate=day(world, 1))
    assert first == {
        "id": first["id"],
        "packageId": package["id"],
        "startDate": day(world, 1),
        "seatsTotal": 8,
        "seatsHeld": 0,
        "seatsBooked": 0,
        "seatsLeft": 8,
        "status": "open",
        "version": 1,
    }
    await added(world, await world.add("packages"))
    listed = await world.call("GET", f"packages/{package['id']}/departures")
    assert listed.json() == [first, later]
    for method in ("GET", "POST"):
        body = {"startDate": day(world, 5), "seatsTotal": 5}
        path = f"packages/{new_id()}/departures"
        response = await world.call(method, path, body if method == "POST" else None)
        assert response.status_code == 404


async def test_rules_for_a_date(world: World) -> None:
    package = await world.add("packages")  # a group of at most 10
    await added(world, package, startDate=day(world, 30))
    cases: list[tuple[dict[str, Any], str, str | None]] = [
        ({"startDate": day(world, 0)}, "startDate", "past"),
        ({"startDate": day(world, -3)}, "startDate", "past"),
        ({"startDate": day(world, 30)}, "startDate", "taken"),
        ({"startDate": "2027-02-30"}, "startDate", None),
        ({"startDate": "2027-02-03T00:00:00Z"}, "startDate", None),
        ({"startDate": 20000}, "startDate", None),
        ({"seatsTotal": 0}, "seatsTotal", None),
        ({"seatsTotal": 31}, "seatsTotal", None),
        ({"seatsTotal": 11}, "seatsTotal", "above_group"),
        ({"seatsBooked": 1}, "seatsBooked", None),
        ({"seatsLeft": 1}, "seatsLeft", None),
        ({"status": "sold_out"}, "status", None),
        ({"packageId": package["id"]}, "packageId", None),
    ]
    for fields, path, code in cases:
        response = await create(world, package, **{"startDate": day(world, 40)} | fields)
        assert problem(response) == (422, "validation", [path]), fields
        if code:
            assert response.json()["fields"][0]["code"] == code


async def test_the_same_date_at_the_same_moment(world: World) -> None:
    package = await world.add("packages")
    made = await asyncio.gather(*(create(world, package) for _ in range(3)))
    assert sorted(r.status_code for r in made) == [201, 422, 422]
    refused = [r for r in made if r.status_code == 422]
    assert {r.json()["fields"][0]["code"] for r in refused} == {"taken"}


async def test_changing_a_date(world: World) -> None:
    package = await world.add("packages")
    item = await added(world, package)
    await added(world, package, startDate=day(world, 50))
    moved = (await change(world, item, startDate=day(world, 45), seatsTotal=6)).json()
    assert (moved["startDate"], moved["seatsLeft"], moved["version"]) == (day(world, 45), 6, 2)
    stale = await change(world, item, seatsTotal=9)
    assert problem(stale)[:2] == (409, "version_conflict")
    assert stale.json()["current"] == moved
    taken = await change(world, moved, startDate=day(world, 50))
    assert taken.json()["fields"][0]["code"] == "taken"

    await take_seats(world, moved, booked=3, held=1)
    fewer = await change(world, moved, seatsTotal=3)
    assert problem(fewer) == (422, "validation", ["seatsTotal"])
    assert fewer.json()["fields"][0]["code"] == "below_booked"
    other = await change(world, moved, startDate=day(world, 46))
    assert other.json()["fields"][0]["code"] == "has_bookings"
    tight = (await change(world, moved, seatsTotal=4)).json()
    assert (tight["seatsLeft"], tight["seatsBooked"], tight["seatsHeld"]) == (0, 3, 1)
    # A field that is not sent stays as it is.
    closed = (await change(world, tight, status="closed")).json()
    body = {"startDate": closed["startDate"], "seatsTotal": 5, "version": closed["version"]}
    after = await world.call("PATCH", f"departures/{closed['id']}", body)
    assert after.json()["status"] == "closed"


async def test_a_date_that_has_begun_can_still_be_closed(world: World) -> None:
    item = await added(world, await world.add("packages"), startDate=day(world, 1))
    item["startDate"] = day(world, -1)
    async with world.api.db.engine.begin() as conn:
        await conn.execute(
            text("UPDATE departures SET start_date = :day"),
            {"day": date.fromisoformat(item["startDate"])},
        )
    assert (await change(world, item, status="closed")).status_code == 200


async def test_more_seats_than_the_group_from_before_can_stay(world: World) -> None:
    package = await world.add("packages")
    item = await added(world, package, seatsTotal=10)
    await world.change("packages", package, groupSize={"min": 1, "max": 6})
    assert (await change(world, item, status="closed")).status_code == 200
    assert problem(await create(world, package, seatsTotal=7))[2] == ["seatsTotal"]


async def test_cancelling_is_final_and_needs_the_password(world: World) -> None:
    item = await added(world, await world.add("packages"))
    assert problem(await change(world, item, status="cancelled"))[:2] == (403, "reauth_required")
    await world.api.confirm_password()
    item = (await change(world, item, status="cancelled")).json()
    assert item["status"] == "cancelled"
    for status in ("open", "closed"):
        assert problem(await change(world, item, status=status))[:2] == (409, "invalid_state")
    entry = (await audit_entries(world.api, world.admin, "departure"))[-1]
    assert entry["changes"] == [{"path": "status", "from": "open", "to": "cancelled"}]


async def test_deleting_a_date(world: World) -> None:
    package = await world.add("packages")
    item, booked, held = [
        await added(world, package, startDate=day(world, n)) for n in (10, 11, 12)
    ]
    path = f"departures/{item['id']}"
    assert problem(await world.call("DELETE", path))[:2] == (403, "reauth_required")
    await world.api.confirm_password()
    await take_seats(world, booked, booked=1)
    await take_seats(world, held, booked=0, held=1)
    for used in (booked, held):
        refused = await world.call("DELETE", f"departures/{used['id']}")
        assert problem(refused)[:2] == (409, "in_use")
    assert (await world.call("DELETE", path)).status_code == 204
    assert (await world.call("DELETE", path)).status_code == 404


async def test_the_database_never_sells_more_seats_than_there_are(world: World) -> None:
    item = await added(world, await world.add("packages"))
    for booked, held in ((9, 0), (8, 1), (-1, 0), (0, -1)):
        with pytest.raises(IntegrityError, match="seats"):
            await take_seats(world, item, booked, held)


async def test_the_next_date_of_a_package(world: World) -> None:
    package = await world.add("packages")
    assert package["nextDepartureDate"] is None
    await added(world, package, startDate=day(world, 5), status="closed")
    await added(world, package, startDate=day(world, 9))
    await added(world, package, startDate=day(world, 7))
    assert (await world.get("packages", package["id"]))["nextDepartureDate"] == day(world, 7)


async def test_changes_are_audited(world: World) -> None:
    package = await world.add("packages")
    item = await added(world, package)
    await change(world, item, seatsTotal=9)
    await world.api.confirm_password()
    await world.call("DELETE", f"departures/{item['id']}")
    entries = await audit_entries(world.api, world.admin, "departure")
    assert [(e["action"], e["entityId"]) for e in entries] == [
        (f"departure.{action}", item["id"]) for action in ("create", "update", "delete")
    ]
    assert entries[1]["changes"] == [{"path": "seatsTotal", "from": 8, "to": 9}]
