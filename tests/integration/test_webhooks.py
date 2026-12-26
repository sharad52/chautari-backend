"""What the provider tells us, and nobody else can (PY-04 to PY-06, PY-08)."""

import asyncio
import json
from datetime import timedelta
from typing import Any

import pytest

from app.core.signing import sign
from tests.helpers import captured_logs
from tests.integration.booking_world import (
    Traveller,
    Trip,
    audited,
    force_status,
    news,
    rows,
    seats,
    webhook,
)
from tests.integration.content_data import problem
from tests.integration.content_world import World


async def events(world: World) -> list[tuple[str, str]]:
    found = await rows(world, "SELECT outcome, result FROM payment_events ORDER BY received_at, id")
    return [(row["outcome"], row["result"]) for row in found]


async def test_a_paid_booking(world: World, trip: Trip, traveller: Traveller) -> None:
    booking = await traveller.book(trip, 3)
    started = await traveller.pay(booking)
    done = await webhook(world, news(booking, started["paymentId"], "paid"))
    assert (done.status_code, done.content) == (204, b"")
    after = await traveller.read(booking["bookingNumber"])
    assert (after["status"], after["version"]) == ("pending_confirmation", 2)
    assert after["amountPaid"] == after["total"]
    assert "holdExpiresAt" not in after
    (payment,) = after["payments"]
    assert (payment["status"], payment["failureCode"]) == ("succeeded", None)
    assert payment["verifiedAt"] is not None
    assert await seats(world, trip.date["id"]) == (0, 3)
    assert await events(world) == [("paid", "applied")]
    assert await audited(world) == [
        (
            "system",
            "booking.pay",
            [{"path": "status", "from": "pending_payment", "to": "pending_confirmation"}],
        )
    ]
    (email,) = await world.api.deliver()
    assert email.to == traveller.visitor.email
    assert booking["bookingNumber"] in email.text
    assert "USD 3,750.00" in email.text


async def test_who_may_say_so(world: World, trip: Trip, traveller: Traveller) -> None:
    booking = await traveller.book(trip)
    message = news(booking, (await traveller.pay(booking))["paymentId"], "paid")
    body = json.dumps(message).encode()
    secret = world.api.settings.payment_webhook_secret.get_secret_value()
    now = world.api.clock.now()
    good = sign(secret, body, now)
    refused = [
        await webhook(world, body, signature=""),
        await webhook(world, body, signature=sign("x" * 40, body, now)),
        await webhook(world, body + b" ", signature=good),
        await webhook(world, body, signature=sign(secret, body, now - timedelta(seconds=301))),
        await webhook(world, body, signature=good, provider="stripe"),
        await webhook(world, b"not json", signature=good),
        await world.api.client.post("/api/v1/payments/webhooks/mock", content=body),
    ]
    assert {problem(answer)[:2] for answer in refused} == {(401, "unauthorized")}
    assert await events(world) == []
    assert (await traveller.read(booking["bookingNumber"]))["status"] == "pending_payment"
    assert (await webhook(world, body, signature=good)).status_code == 204


async def test_a_signed_message_we_cannot_read(world: World) -> None:
    for body in (b"not json", b"[]", b"{}", b"\xff"):
        assert problem(await webhook(world, body))[:2] == (422, "validation")
    assert await events(world) == []


@pytest.mark.parametrize(
    "change",
    [{"amount": 1}, {"currency": "NPR"}, {"reference": "MOCK-other"}],
    ids=["amount", "currency", "reference"],
)
async def test_what_does_not_match_changes_nothing(
    world: World, trip: Trip, traveller: Traveller, change: dict[str, Any]
) -> None:
    booking = await traveller.book(trip)
    started = await traveller.pay(booking)
    before = await traveller.read(booking["bookingNumber"])
    with captured_logs() as logs:
        done = await webhook(world, news(booking, started["paymentId"], "paid", **change))
    assert done.status_code == 204
    assert [log["level"] for log in logs if log["event"] == "payment_mismatch"] == ["error"]
    assert await traveller.read(booking["bookingNumber"]) == before
    assert await events(world) == [("paid", "mismatch")]
    assert await world.api.deliver() == []


async def test_an_unknown_payment(world: World, trip: Trip, traveller: Traveller) -> None:
    booking = await traveller.book(trip)
    unknown = news(booking, "01900000-0000-7000-8000-000000000000", "paid")
    assert (await webhook(world, unknown)).status_code == 204
    assert await events(world) == [("paid", "unknown_payment")]


async def test_the_same_news_many_times(world: World, trip: Trip, traveller: Traveller) -> None:
    booking = await traveller.book(trip, 3)
    started = await traveller.pay(booking)
    message = news(booking, started["paymentId"], "paid")
    answers = await asyncio.gather(*(webhook(world, message) for _ in range(5)))
    again = news(booking, started["paymentId"], "paid")  # the same, with another id
    answers += await asyncio.gather(webhook(world, message), webhook(world, again))
    assert {answer.status_code for answer in answers} == {204}
    assert await seats(world, trip.date["id"]) == (0, 3)
    assert sorted(await events(world)) == [("paid", "applied"), ("paid", "ignored")]
    assert len(await audited(world)) == 1
    assert len(await world.api.deliver()) == 1


@pytest.mark.parametrize("late", ["failed", "cancelled", "pending"])
async def test_paid_stays_paid(world: World, trip: Trip, traveller: Traveller, late: str) -> None:
    booking = await traveller.book(trip)
    started = await traveller.pay(booking)
    await webhook(world, news(booking, started["paymentId"], "paid"))
    before = await traveller.read(booking["bookingNumber"])
    assert (await webhook(world, news(booking, started["paymentId"], late))).status_code == 204
    assert await traveller.read(booking["bookingNumber"]) == before


@pytest.mark.parametrize(
    ("outcome", "shows"),
    [("failed", ("failed", "declined")), ("cancelled", ("cancelled", None))],
)
async def test_not_paid(
    world: World, trip: Trip, traveller: Traveller, outcome: str, shows: tuple[str, str | None]
) -> None:
    booking = await traveller.book(trip)
    started = await traveller.pay(booking)
    await webhook(world, news(booking, started["paymentId"], "pending"))
    shown = await traveller.read(booking["bookingNumber"])
    assert shown["payments"][0]["status"] == "pending"
    await webhook(world, news(booking, started["paymentId"], outcome))
    shown = await traveller.read(booking["bookingNumber"])
    assert shown["status"] == "pending_payment"
    assert (shown["payments"][0]["status"], shown["payments"][0]["failureCode"]) == shows
    await traveller.pay(booking)  # and they can try again


async def refund_needed(world: World, traveller: Traveller, booking: dict[str, Any]) -> None:
    sent = [email for email in await world.api.deliver() if "refund" in email.subject.lower()]
    assert len(sent) == 2
    assert traveller.visitor.email in {email.to for email in sent}
    assert all(booking["bookingNumber"] in email.text for email in sent)


@pytest.mark.parametrize("how", ["expired", "cancelled"])
async def test_money_for_a_booking_that_ended(
    world: World, trip: Trip, traveller: Traveller, how: str
) -> None:
    booking = await traveller.book(trip, 3)
    started = await traveller.pay(booking)
    if how == "expired":
        await traveller.wait(minutes=30)
    else:
        await traveller.call("POST", f"bookings/{booking['bookingNumber']}/cancel")
    assert (await traveller.read(booking["bookingNumber"]))["status"] == how
    await webhook(world, news(booking, started["paymentId"], "paid"))
    after = await traveller.read(booking["bookingNumber"])
    assert (after["status"], after["amountPaid"]["amount"]) == (how, 0)
    assert after["payments"][0]["status"] == "succeeded"
    assert await seats(world, trip.date["id"]) == (0, 0)
    assert await events(world) == [("paid", "refund_needed")]
    await refund_needed(world, traveller, booking)


async def test_two_checkouts_paid(world: World, trip: Trip, traveller: Traveller) -> None:
    booking = await traveller.book(trip, 3)
    first = await traveller.pay(booking)
    second = await traveller.pay(booking)
    await webhook(world, news(booking, first["paymentId"], "paid"))  # the one we replaced
    shown = await traveller.read(booking["bookingNumber"])
    assert shown["status"] == "pending_confirmation"
    assert [payment["status"] for payment in shown["payments"]] == ["succeeded", "cancelled"]
    assert len(await world.api.deliver()) == 1
    await webhook(world, news(booking, second["paymentId"], "paid"))
    after = await traveller.read(booking["bookingNumber"])
    assert after["amountPaid"] == after["total"]
    assert await seats(world, trip.date["id"]) == (0, 3)
    await refund_needed(world, traveller, booking)


async def test_paid_although_we_gave_up_on_the_provider(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    booking = await traveller.book(trip)
    world.api.provider.fault = TimeoutError()
    await traveller.send_payment(booking)
    (payment,) = (await traveller.read(booking["bookingNumber"]))["payments"]
    assert payment["status"] == "failed"
    await webhook(world, news(booking, payment["id"], "paid"))
    assert (await traveller.read(booking["bookingNumber"]))["status"] == "pending_confirmation"


async def test_paid_after_the_account_was_deleted(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    booking = await traveller.book(trip)
    started = await traveller.pay(booking)
    gone = await traveller.call("DELETE", "auth/me", {"password": traveller.visitor.password})
    assert gone.status_code == 204
    await world.api.deliver()
    assert (await webhook(world, news(booking, started["paymentId"], "paid"))).status_code == 204
    (email,) = await world.api.deliver()  # to the owner; the visitor has no address any more
    assert booking["bookingNumber"] in email.text


async def test_nothing_the_provider_sends_is_kept(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    booking = await traveller.book(trip)
    started = await traveller.pay(booking)
    message = news(booking, started["paymentId"], "paid", card="4111111111111111", amount=1)
    body = json.dumps(message).encode()
    secret = world.api.settings.payment_webhook_secret.get_secret_value()
    signature = sign(secret, body, world.api.clock.now())
    with captured_logs() as logs:
        await webhook(world, body, signature=signature)
        await webhook(world, body, signature=signature + "0")
        await webhook(world, b"4111111111111111")
    stored = await rows(world, "SELECT * FROM payment_events")
    stored += await rows(world, "SELECT * FROM payments")
    assert stored
    assert {log["event"] for log in logs} >= {"payment_mismatch", "payment_webhook_refused"}
    for secret_part in ("4111111111111111", signature.split("v1=")[1], secret):
        assert secret_part not in str(logs)
        assert secret_part not in str(stored)


async def test_a_confirmed_booking_is_left_alone(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    booking = await traveller.book(trip)
    started = await traveller.pay(booking)
    await force_status(world, booking["id"], "confirmed")
    await webhook(world, news(booking, started["paymentId"], "paid"))
    assert (await traveller.read(booking["bookingNumber"]))["status"] == "confirmed"
    await refund_needed(world, traveller, booking)
