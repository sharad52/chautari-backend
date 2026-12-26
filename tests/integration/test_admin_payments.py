"""/admin/payments: read only."""

from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import text

from tests.integration.booking_world import (
    Traveller,
    Trip,
    another_traveller,
    counted_queries,
    news,
    rows,
    webhook,
)
from tests.integration.content_world import World

STATUSES = ("initiated", "pending", "succeeded", "failed", "cancelled", "refunded")


async def listed(world: World, **params: Any) -> list[str]:
    found = await world.call("GET", "payments", **params)
    assert found.status_code == 200, found.text
    page = found.json()
    assert page["total"] == len(page["items"])
    return [item["id"] for item in page["items"]]


async def force(world: World, payment_id: str, status: str) -> None:
    async with world.api.db.engine.begin() as conn:
        await conn.execute(
            text("UPDATE payments SET status = :status, verified_at = created_at WHERE id = :id"),
            {"status": status, "id": payment_id},
        )


async def test_a_payment_and_what_it_leaves_out(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    booking = await traveller.book(trip)
    started = await traveller.pay(booking)
    async with world.api.db.engine.begin() as conn:
        await conn.execute(text("""UPDATE payments SET return_params = '{"said": "secret"}'"""))
    assert (await webhook(world, news(booking, started["paymentId"], "paid"))).status_code < 300
    shown = await world.call("GET", f"payments/{started['paymentId']}")
    assert shown.status_code == 200, shown.text
    payment = shown.json()
    assert payment.pop("createdAt")
    assert payment.pop("verifiedAt")
    assert payment == {
        "id": started["paymentId"],
        "status": "succeeded",
        "amount": booking["total"],
        "failureCode": None,
        "bookingId": booking["id"],
        "bookingNumber": booking["bookingNumber"],
        "provider": "mock",
        "providerReference": f"MOCK-{started['paymentId']}",
    }
    listing = await world.call("GET", "payments")
    assert listing.json()["items"] == [shown.json()]
    for answer in (shown.text, listing.text):
        assert "secret" not in answer
        assert started["redirectUrl"] not in answer


@pytest.mark.parametrize("status", STATUSES)
async def test_filter_by_status(
    world: World, trip: Trip, traveller: Traveller, status: str
) -> None:
    payment = (await traveller.pay(await traveller.book(trip)))["paymentId"]
    await force(world, payment, status)
    for other in STATUSES:
        assert await listed(world, status=other) == ([payment] if other == status else []), other


async def test_a_checkout_whose_time_is_over(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    payment = (await traveller.pay(await traveller.book(trip)))["paymentId"]
    async with world.api.db.engine.begin() as conn:
        await conn.execute(text("UPDATE payments SET expires_at = created_at"))
    shown = (await world.call("GET", f"payments/{payment}")).json()
    assert (shown["status"], shown["failureCode"]) == ("cancelled", "expired")
    assert await listed(world, status="initiated") == []
    assert await listed(world, status="cancelled") == [payment]
    (row,) = await rows(world, "SELECT status FROM payments")
    assert row["status"] == "initiated"  # reading changes nothing


async def test_search_and_order(world: World, trip: Trip, traveller: Traveller) -> None:
    one = await traveller.book(trip)
    first = (await traveller.pay(one))["paymentId"]
    world.api.clock.advance(seconds=1)
    two = await traveller.book(trip)
    second = (await traveller.pay(two))["paymentId"]
    assert await listed(world) == [second, first]
    assert await listed(world, q=one["bookingNumber"].lower()) == [first]
    assert await listed(world, q=f"mock-{second}") == [second]
    assert await listed(world, q=f"{two['bookingNumber']} MOCK") == [second]
    assert await listed(world, q=one["bookingNumber"], status="succeeded") == []
    for q in ("%", "_", "'", "\\", "x" * 100, traveller.visitor.email):
        assert await listed(world, q=q) == [], q


async def test_pages_do_not_overlap_and_ask_no_more(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    guest = await another_traveller(world.api, "guest")
    made = {(await who.pay(await who.book(trip)))["paymentId"] for who in (traveller, guest)}
    asked, seen = [], []
    for size, page in ((1, 1), (1, 2), (2, 1)):
        with counted_queries(world) as counted:
            found = await world.call("GET", "payments", page=page, pageSize=size)
        assert found.json()["total"] == 2
        seen += [item["id"] for item in found.json()["items"]] if size == 1 else []
        asked.append(len(counted))
    assert (len(seen), set(seen)) == (2, made)
    assert len(set(asked)) == 1


@pytest.mark.parametrize(
    "params", [{"sort": "createdAt"}, {"status": "paid"}, {"q": ""}, {"bookingId": "1"}]
)
async def test_an_unknown_filter_is_refused(world: World, params: dict[str, Any]) -> None:
    assert (await world.call("GET", "payments", **params)).status_code == 422


async def test_nothing_can_be_changed_and_others_see_nothing(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    payment = (await traveller.pay(await traveller.book(trip)))["paymentId"]
    assert (await world.call("GET", f"payments/{uuid4()}")).status_code == 404
    for path in ("payments", f"payments/{payment}"):
        for method in ("POST", "PUT", "PATCH", "DELETE"):
            assert (await world.call(method, path, {})).status_code == 405, (method, path)
        assert (await traveller.call("GET", f"admin/{path}")).status_code in {401, 403}
