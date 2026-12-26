"""POST /payments: a hosted checkout for the booking's stored total."""

import asyncio
from datetime import datetime, timedelta
from typing import Any
from urllib.parse import parse_qs, urlsplit
from uuid import UUID, uuid4

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.modules.bookings import payments
from tests.integration.booking_world import (
    Traveller,
    Trip,
    another_traveller,
    force_status,
    seats,
    set_date,
)
from tests.integration.content_data import problem
from tests.integration.content_world import World


async def statuses(traveller: Traveller, booking: dict[str, Any]) -> list[tuple[str, str | None]]:
    found = await traveller.read(booking["bookingNumber"])
    return [(payment["status"], payment["failureCode"]) for payment in found["payments"]]


async def test_a_checkout_for_the_stored_total(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    booking = await traveller.book(trip, 3)
    started = await traveller.pay(booking)
    assert set(started) == {"paymentId", "redirectUrl", "expiresAt"}
    expires = datetime.fromisoformat(started["expiresAt"])
    assert expires == world.api.clock.now() + timedelta(minutes=15)
    url = urlsplit(started["redirectUrl"])
    assert (url.scheme, url.netloc) == ("https", "checkout.localhost")

    (asked,) = world.api.provider.asked
    assert asked.payment_id == UUID(started["paymentId"])
    assert (asked.amount, asked.currency) == (375_000, "USD")
    back = urlsplit(asked.return_url)
    site = urlsplit(world.api.settings.frontend_url)
    assert (back.scheme, back.netloc, back.path) == (site.scheme, site.netloc, "/payments/return")
    assert parse_qs(back.query) == {
        "payment": [started["paymentId"]],
        "booking": [booking["bookingNumber"]],
    }
    shown = await traveller.read(booking["bookingNumber"])
    assert shown["payments"] == [
        {
            "id": started["paymentId"],
            "status": "initiated",
            "amount": {"amount": 375_000, "currency": "USD"},
            "verifiedAt": None,
            "failureCode": None,
        }
    ]
    assert shown["status"] == "pending_payment"


@pytest.mark.parametrize("field", ["amount", "total", "currency", "returnUrl", "status"])
async def test_nobody_names_the_amount(trip: Trip, traveller: Traveller, field: str) -> None:
    booking = await traveller.book(trip)
    refused = await traveller.send_payment(booking, **{field: "1"})
    assert problem(refused) == (422, "validation", [field])


async def test_whose_booking(world: World, trip: Trip, traveller: Traveller) -> None:
    booking = await traveller.book(trip)
    other = await another_traveller(world.api, "bina")
    theirs = await other.send_payment(booking)
    unknown = await other.send_payment({"bookingNumber": "HST-222222"})
    assert problem(theirs) == problem(unknown) == (404, "not_found", [])
    malformed = await other.send_payment({"bookingNumber": "HST-1"})
    assert problem(malformed) == (422, "validation", ["bookingNumber"])
    no_key = await traveller.call("POST", "payments", {"bookingNumber": booking["bookingNumber"]})
    assert problem(no_key) == (422, "validation", ["Idempotency-Key"])


@pytest.mark.parametrize(
    "status",
    ["pending_confirmation", "confirmed", "cancellation_requested", "cancelled", "expired"],
)
async def test_only_an_unpaid_booking_is_paid(
    world: World, trip: Trip, traveller: Traveller, status: str
) -> None:
    booking = await traveller.book(trip)
    await force_status(world, booking["id"], status)
    assert problem(await traveller.send_payment(booking))[:2] == (409, "invalid_state")
    assert world.api.provider.asked == []


async def test_not_after_the_hold_or_for_a_cancelled_date(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    booking = await traveller.book(trip)
    await set_date(world, trip.date["id"], status="cancelled")
    assert problem(await traveller.send_payment(booking))[:2] == (409, "departure_cancelled")
    await set_date(world, trip.date["id"], status="open")
    await traveller.wait(minutes=30)
    assert problem(await traveller.send_payment(booking))[:2] == (409, "invalid_state")


async def test_a_checkout_ends_with_the_hold(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    booking = await traveller.book(trip)
    await traveller.wait(minutes=25)
    assert (await traveller.pay(booking))["expiresAt"] == booking["holdExpiresAt"]


async def test_the_same_key_gives_the_same_checkout(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    booking, key = await traveller.book(trip), str(uuid4())
    answers = await asyncio.gather(*(traveller.send_payment(booking, key) for _ in range(5)))
    assert {answer.status_code for answer in answers} == {201}
    assert len({answer.text for answer in answers}) == 1
    assert len(await statuses(traveller, booking)) == 1

    second = await traveller.book(trip)
    refused = await traveller.send_payment(second, key)
    assert problem(refused)[:2] == (409, "idempotency_mismatch")


async def test_a_new_checkout_replaces_the_abandoned_one(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    booking, key = await traveller.book(trip), str(uuid4())
    first = await traveller.send_payment(booking, key)
    await traveller.wait(seconds=1)
    second = await traveller.pay(booking)
    assert second["paymentId"] != first.json()["paymentId"]
    assert await statuses(traveller, booking) == [("cancelled", "replaced"), ("initiated", None)]
    assert problem(await traveller.send_payment(booking, key))[:2] == (409, "invalid_state")


async def test_five_checkouts_at_once_leave_one(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    booking = await traveller.book(trip)
    answers = await asyncio.gather(*(traveller.send_payment(booking) for _ in range(5)))
    assert {answer.status_code for answer in answers} <= {201, 409}
    shown = [status for status, _ in await statuses(traveller, booking)]
    assert shown.count("initiated") == 1
    assert shown.count("cancelled") == 4


async def test_an_abandoned_checkout_ends_by_itself(trip: Trip, traveller: Traveller) -> None:
    booking = await traveller.book(trip)
    await traveller.pay(booking)
    await traveller.wait(minutes=15)
    # The frontend counts the ended ones to make the key of the next try.
    assert await statuses(traveller, booking) == [("cancelled", "expired")]
    await traveller.pay(booking)
    await traveller.wait(minutes=15)
    assert (await traveller.read(booking["bookingNumber"]))["status"] == "expired"
    assert await statuses(traveller, booking) == [("cancelled", "expired")] * 2


async def test_cancelling_ends_the_checkout(world: World, trip: Trip, traveller: Traveller) -> None:
    booking = await traveller.book(trip)
    await traveller.pay(booking)
    done = await traveller.call("POST", f"bookings/{booking['bookingNumber']}/cancel")
    assert done.json()["payments"][0]["status"] == "cancelled"
    assert await statuses(traveller, booking) == [("cancelled", "booking_cancelled")]


async def test_nothing_moves_while_the_provider_is_deciding(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    booking = await traveller.book(trip)
    await traveller.pay(booking)
    async with world.api.db.engine.begin() as conn:
        await conn.execute(text("UPDATE payments SET status = 'pending'"))
    assert problem(await traveller.send_payment(booking))[:2] == (409, "invalid_state")
    cancel = await traveller.call("POST", f"bookings/{booking['bookingNumber']}/cancel")
    assert problem(cancel)[:2] == (409, "invalid_state")
    assert await seats(world, trip.date["id"]) == (2, 0)


@pytest.mark.parametrize(
    "url",
    [
        "http://checkout.localhost/pay",
        "https://evil.example/pay",
        "https://checkout.localhost.evil.example/pay",
        "https://checkout.localhost@evil.example/pay",
        "https://user:pw@checkout.localhost/pay",
        "https://checkout.localhost:8443/pay",
        "/pay",
        "javascript:alert(1)",
    ],
)
async def test_people_are_sent_to_listed_hosts_only(
    world: World, trip: Trip, traveller: Traveller, url: str
) -> None:
    booking = await traveller.book(trip)
    world.api.provider.url = url
    refused = await traveller.send_payment(booking)
    assert problem(refused)[:2] == (503, "server")
    assert url not in refused.text
    assert await statuses(traveller, booking) == [("failed", "provider_unavailable")]


async def test_a_provider_that_is_down(world: World, trip: Trip, traveller: Traveller) -> None:
    booking = await traveller.book(trip)
    world.api.provider.fault = RuntimeError("card 4111111111111111")
    refused = await traveller.send_payment(booking)
    assert problem(refused)[:2] == (503, "server")
    assert "4111" not in refused.text
    assert await statuses(traveller, booking) == [("failed", "provider_unavailable")]
    world.api.provider.fault = None
    assert (await traveller.pay(booking))["redirectUrl"].startswith("https://")


async def test_a_slow_provider_holds_no_locks(
    world: World, trip: Trip, traveller: Traveller, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(payments, "PROVIDER_TIMEOUT_S", 1.5)
    booking = await traveller.book(trip)
    world.api.provider.wait = asyncio.Event()  # never set: the provider does not answer
    slow = asyncio.create_task(traveller.send_payment(booking))
    await world.api.provider.was_asked.wait()
    async with asyncio.timeout(1):  # the same visitor, date, booking and payment
        await traveller.read(booking["bookingNumber"])
        cancelled = await traveller.call("POST", f"bookings/{booking['bookingNumber']}/cancel")
    assert cancelled.status_code == 200
    assert problem(await slow)[:2] == (503, "server")
    assert await statuses(traveller, booking) == [("cancelled", "booking_cancelled")]


async def test_ten_payments_an_hour(trip: Trip, traveller: Traveller) -> None:
    booking, key = await traveller.book(trip), str(uuid4())
    for _ in range(10):
        assert (await traveller.send_payment(booking, key)).status_code == 201
    assert problem(await traveller.send_payment(booking, key))[:2] == (429, "rate_limited")


async def test_the_database_allows_one_open_payment(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    booking = await traveller.book(trip)
    await traveller.pay(booking)
    await traveller.pay(booking)
    for change in ("status = 'initiated'", "status = 'succeeded'", "status = 'paid'"):
        with pytest.raises(IntegrityError):
            async with world.api.db.engine.begin() as conn:
                await conn.execute(text(f"UPDATE payments SET {change}"))  # noqa: S608
