"""A published package with a date, as the booking tests need it."""

from datetime import timedelta
from typing import Any

from sqlalchemy import text

from app.core.dates import nepal_date
from tests.integration.content_world import World


def day(world: World, offset: int) -> str:
    return (nepal_date(world.api.clock.now()) + timedelta(days=offset)).isoformat()


async def add_date(world: World, package: dict[str, Any], **fields: Any) -> dict[str, Any]:
    body = {"startDate": day(world, 30), "seatsTotal": 8} | fields
    made = await world.call("POST", f"packages/{package['id']}/departures", body)
    assert made.status_code == 201, made.text
    item: dict[str, Any] = made.json()
    return item


async def set_date(world: World, date_id: str, **columns: Any) -> None:
    """Straight into the table: past dates and taken seats cannot be made through the API."""
    names = ", ".join(f"{name} = :{name}" for name in columns)
    async with world.api.db.engine.begin() as conn:
        await conn.execute(
            text(f"UPDATE departures SET {names} WHERE id = :id"),  # noqa: S608  # our own names
            columns | {"id": date_id},
        )


async def seats(world: World, date_id: str) -> tuple[int, int]:
    """Held and booked."""
    async with world.api.db.engine.connect() as conn:
        row = (
            await conn.execute(
                text("SELECT seats_held, seats_booked FROM departures WHERE id = :id"),
                {"id": date_id},
            )
        ).one()
    return row[0], row[1]
