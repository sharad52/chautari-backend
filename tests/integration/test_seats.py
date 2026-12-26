"""What the catalogue tells bookings: the price, and whether a date can be booked."""

from datetime import timedelta
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.core.dates import nepal_date
from app.core.errors import AppError, NotFoundError
from app.core.ids import new_id
from app.modules.catalog.seats import SeatService, SeatState
from tests.integration.booking_world import add_date, seats, set_date
from tests.integration.content_world import World

pytestmark = pytest.mark.usefixtures("site")


async def refusal(
    world: World, package_id: str, date_id: str, people: int
) -> tuple[int, str, str | None] | None:
    """Status, code and field; None when the date can be booked."""
    async with world.api.db.sessionmaker() as session:
        service = SeatService(session, world.api.clock)
        package = await service.bookable(UUID(package_id))
        try:
            await service.check(package, UUID(date_id), people, lock=False)
        except AppError as error:
            if error.fields:
                return int(error.status), error.fields[0].code, error.fields[0].path
            return int(error.status), error.error_code.value, None
    return None


async def test_price_and_group_come_from_the_package(world: World) -> None:
    item = await world.add("packages", publish=True)
    async with world.api.db.sessionmaker() as session:
        package = await SeatService(session, world.api.clock).bookable(UUID(item["id"]))
    assert (package.slug, package.title) == (item["slug"], item["title"])
    assert (package.price_amount, package.price_currency) == (125_000, "USD")
    assert (package.group_min, package.group_max) == (2, 10)


@pytest.mark.parametrize("hidden", ["packages", "routes", "destinations"])
async def test_only_what_visitors_see_can_be_booked(world: World, hidden: str) -> None:
    item = await world.add("packages", publish=True)
    ids = {"packages": "id", "routes": "routeId", "destinations": "destinationId"}
    await set_hidden(world, hidden, item[ids[hidden]])
    async with world.api.db.sessionmaker() as session:
        service = SeatService(session, world.api.clock)
        with pytest.raises(NotFoundError):
            await service.bookable(UUID(item["id"]))
        with pytest.raises(NotFoundError):
            await service.bookable(new_id())


async def set_hidden(world: World, table: str, item_id: str) -> None:
    async with world.api.db.engine.begin() as conn:
        await conn.execute(
            text(f"UPDATE {table} SET status = 'draft' WHERE id = :id"),  # noqa: S608
            {"id": item_id},
        )


async def test_which_dates_can_be_booked(world: World) -> None:
    package = await world.add("packages", publish=True)  # groups of 2 to 10
    date = await add_date(world, package)
    pid, did = package["id"], date["id"]
    assert await refusal(world, pid, did, 2) is None
    assert await refusal(world, pid, did, 8) is None
    assert await refusal(world, pid, str(new_id()), 2) == (422, "not_found", "departureId")
    other = await world.add("packages", publish=True)
    assert await refusal(world, other["id"], did, 2) == (422, "not_found", "departureId")
    assert await refusal(world, pid, did, 9) == (409, "not_enough_seats", None)
    assert await refusal(world, pid, did, 11) == (422, "above_group_maximum", "people")
    assert await refusal(world, pid, did, 1) == (422, "below_group_minimum", "people")

    await set_date(world, did, seats_booked=1)
    assert await refusal(world, pid, did, 1) is None  # joins the one who is going
    await set_date(world, did, seats_booked=3, seats_held=5)
    assert await refusal(world, pid, did, 1) == (409, "sold_out", None)
    assert await refusal(world, pid, did, 11) == (409, "sold_out", None)
    await set_date(world, did, seats_booked=0, seats_held=0, status="closed")
    assert await refusal(world, pid, did, 2) == (409, "sold_out", None)


async def test_dates_that_have_started_or_are_cancelled(world: World) -> None:
    package = await world.add("packages", publish=True)
    date = await add_date(world, package)
    today = nepal_date(world.api.clock.now())
    past = (422, "past_departure", "departureId")
    for days, expected in ((0, past), (-3, past), (1, None)):
        await set_date(world, date["id"], start_date=today + timedelta(days=days))
        assert await refusal(world, package["id"], date["id"], 2) == expected
    await set_date(world, date["id"], status="cancelled", start_date=today)
    assert (await refusal(world, package["id"], date["id"], 2)) == (
        409,
        "departure_cancelled",
        None,
    )


async def test_moving_seats(world: World) -> None:
    package = await world.add("packages", publish=True)
    date = await add_date(world, package)

    async def move(people: int, old: SeatState, new: SeatState) -> tuple[int, int]:
        async with world.api.db.sessionmaker() as session:
            service = SeatService(session, world.api.clock)
            locked = await service.lock(UUID(date["id"]))
            await service.move(locked, people, old, new)
            await session.commit()
        return await seats(world, date["id"])

    assert await move(3, SeatState.NONE, SeatState.HELD) == (3, 0)
    assert await move(2, SeatState.NONE, SeatState.HELD) == (5, 0)
    assert await move(3, SeatState.HELD, SeatState.BOOKED) == (2, 3)
    assert await move(2, SeatState.HELD, SeatState.NONE) == (0, 3)
    assert await move(1, SeatState.BOOKED, SeatState.NONE) == (0, 2)
    assert await move(1, SeatState.BOOKED, SeatState.BOOKED) == (0, 2)
    with pytest.raises(IntegrityError):
        await move(1, SeatState.HELD, SeatState.NONE)
    with pytest.raises(IntegrityError):
        await move(7, SeatState.NONE, SeatState.HELD)
    assert await seats(world, date["id"]) == (0, 2)
