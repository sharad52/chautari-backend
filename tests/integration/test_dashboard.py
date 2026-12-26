"""GET /admin/dashboard: what needs the owner's attention."""

from typing import Any

from sqlalchemy import text

from tests.integration.booking_world import (
    Traveller,
    Trip,
    another_traveller,
    counted_queries,
    end_holds,
    force_status,
    news,
    webhook,
)
from tests.integration.content_world import World

KINDS = {
    "destinations": ("destination", "name"),
    "routes": ("route", "name"),
    "guides": ("guide", "name"),
    "packages": ("package", "title"),
    "pages": ("page", "title"),
    "faqs": ("faq", "question"),
    "testimonials": ("testimonial", "authorName"),
}


async def dashboard(world: World) -> dict[str, Any]:
    found = await world.call("GET", "dashboard")
    assert found.status_code == 200, found.text
    shown: dict[str, Any] = found.json()
    return shown


async def test_an_empty_site(world: World) -> None:
    assert await dashboard(world) == {
        "awaitingAction": {
            "pendingConfirmation": 0,
            "cancellationRequests": 0,
            "failedPayments": 0,
        },
        "recentBookings": [],
        "drafts": [],
    }


async def test_what_waits_for_the_owner(world: World, trip: Trip, traveller: Traveller) -> None:
    async def counts() -> tuple[int, int, int]:
        waiting = (await dashboard(world))["awaitingAction"]
        return (
            waiting["pendingConfirmation"],
            waiting["cancellationRequests"],
            waiting["failedPayments"],
        )

    booking = await traveller.book(trip)
    assert await counts() == (0, 0, 0)
    await force_status(world, booking["id"], "pending_confirmation")
    assert await counts() == (1, 0, 0)
    await force_status(world, booking["id"], "cancellation_requested")
    assert await counts() == (0, 1, 0)
    await force_status(world, booking["id"], "confirmed")
    assert await counts() == (0, 0, 0)


async def test_failed_payments_are_those_nobody_has_repaired(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    async def failed() -> int:
        count: int = (await dashboard(world))["awaitingAction"]["failedPayments"]
        return count

    async def fails(booking: dict[str, Any]) -> None:
        payment = await traveller.pay(booking)
        told = await webhook(world, news(booking, payment["paymentId"], "failed"))
        assert told.status_code < 300
        world.api.clock.advance(seconds=1)

    one, two = await traveller.book(trip), await traveller.book(trip)
    await fails(one)
    await fails(one)  # twice, but one booking
    assert await failed() == 1
    await fails(two)
    assert await failed() == 2
    again = await traveller.pay(one)  # they are trying again
    assert await failed() == 1
    paid = await webhook(world, news(one, again["paymentId"], "paid"))
    assert paid.status_code < 300
    assert await failed() == 1
    await end_holds(world)  # nothing to repair any more
    assert await failed() == 0


async def test_the_newest_bookings(world: World, trip: Trip, traveller: Traveller) -> None:
    async with world.api.db.engine.begin() as conn:
        await conn.execute(text("UPDATE departures SET seats_total = 30"))
        await conn.execute(text("UPDATE packages SET group_max = 30"))
    made = []
    for name in ("one", "two", "three", "four"):
        guest = await another_traveller(world.api, name)
        for _ in range(3):
            made.append(await guest.book(trip))
            world.api.clock.advance(seconds=1)
    shown = (await dashboard(world))["recentBookings"]
    newest = [booking["bookingNumber"] for booking in reversed(made)][:10]
    assert [booking["bookingNumber"] for booking in shown] == newest
    listed = (await world.call("GET", "bookings", pageSize=10)).json()["items"]
    assert shown == listed


async def test_drafts_of_every_kind(world: World, site: str) -> None:
    made = {}
    for kind, (entity, title) in KINDS.items():
        item = await world.add(kind)
        made[item["id"]] = (entity, item[title])
        world.api.clock.advance(seconds=1)
        await world.add(kind, publish=True)
        world.api.clock.advance(seconds=1)
    drafts = (await dashboard(world))["drafts"]
    found = {item["id"]: (item["type"], item["title"]) for item in drafts}
    assert made.items() <= found.items()
    assert {entity for entity, _ in found.values()} == {entity for entity, _ in KINDS.values()}
    times = [item["updatedAt"] for item in drafts]
    assert times == sorted(times, reverse=True)
    assert set(drafts[0]) == {"type", "id", "title", "updatedAt"}
    for kind in KINDS:
        published = (await world.call("GET", kind, status="published")).json()["items"]
        assert published
        assert not {item["id"] for item in published} & found.keys()


async def test_at_most_twenty_drafts_the_newest(world: World, site: str) -> None:
    with counted_queries(world) as few:
        await dashboard(world)
    made = []
    for number in range(22):
        kind = ("pages", "faqs")[number % 2]
        made.append((await world.add(kind))["id"])
        world.api.clock.advance(seconds=1)
    with counted_queries(world) as more:
        drafts = (await dashboard(world))["drafts"]
    assert [item["id"] for item in drafts] == list(reversed(made))[:20]
    assert len(more) == len(few)


async def test_only_superadmins(world: World, traveller: Traveller) -> None:
    assert (await traveller.call("GET", "admin/dashboard")).status_code == 403
    assert (await world.api.client.get("/api/v1/admin/dashboard")).status_code == 401
