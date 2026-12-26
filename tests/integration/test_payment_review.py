"""What the review of payments found."""

import asyncio
from typing import Any
from uuid import uuid4

import pytest
from sqlalchemy import text

from app.modules.bookings import jobs
from app.modules.bookings.jobs import ask_about_payments, expire_bookings
from app.modules.bookings.provider import Event
from tests.helpers import captured_logs
from tests.integration.booking_world import (
    LEAD,
    Traveller,
    Trip,
    blocked,
    holding,
    job,
    make_trip,
    news,
    rows,
    seats,
    set_date,
    webhook,
)
from tests.integration.content_data import problem
from tests.integration.content_world import World


def says(world: World, booking: dict[str, Any], started: dict[str, Any], outcome: str) -> None:
    message = news(booking, started["paymentId"], outcome)
    world.api.provider.found = Event.model_validate(message)


async def payment(world: World, started: dict[str, Any]) -> tuple[str, str | None]:
    query = "SELECT id::text, status, failure_code FROM payments"
    (row,) = [row for row in await rows(world, query) if row["id"] == started["paymentId"]]
    return row["status"], row["failure_code"]


async def refunds(world: World) -> int:
    query = "SELECT count(*) AS n FROM payment_events WHERE result = 'refund_needed'"
    count: int = (await rows(world, query))[0]["n"]
    return count


@pytest.mark.parametrize("left_as", ["expired", "replaced", "booking_cancelled", "pending"])
async def test_money_without_a_webhook_is_found_later(
    world: World, trip: Trip, traveller: Traveller, left_as: str
) -> None:
    booking = await traveller.book(trip, 3)
    started = await traveller.pay(booking)
    if left_as == "replaced":
        await traveller.pay(booking)
    elif left_as == "booking_cancelled":
        await traveller.call("POST", f"bookings/{booking['bookingNumber']}/cancel")
    elif left_as == "pending":
        await webhook(world, news(booking, started["paymentId"], "pending"))
    await traveller.wait(minutes=30)
    await traveller.read(booking["bookingNumber"])  # expires the hold, and asks nobody
    expected = ("pending", None) if left_as == "pending" else ("cancelled", left_as)
    assert await payment(world, started) == expected

    says(world, booking, started, "paid")
    await ask_about_payments(job(world))
    assert await payment(world, started) == ("succeeded", None)
    assert await refunds(world) == 1
    assert await seats(world, trip.date["id"]) == (0, 0)


async def test_an_open_checkout_is_left_alone(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    await traveller.pay(await traveller.book(trip))
    await ask_about_payments(job(world))
    assert world.api.provider.looked_up == []


async def test_it_asks_less_and_less_often_for_two_days(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    await traveller.pay(await traveller.book(trip))
    asked = []
    for quarter in range(1, 4 * 60):
        world.api.clock.advance(minutes=15)
        before = len(world.api.provider.looked_up)
        await ask_about_payments(job(world))
        if len(world.api.provider.looked_up) > before:
            asked.append(quarter / 4)
    assert asked == [0.25, 0.5, 1, 2, 4, 8, 14, 20, 26, 32, 38, 44]


@pytest.mark.parametrize("outcome", ["paid", "failed", "cancelled"])
async def test_a_final_answer_ends_the_questions(
    world: World, trip: Trip, traveller: Traveller, outcome: str
) -> None:
    booking = await traveller.book(trip)
    started = await traveller.pay(booking)
    await webhook(world, news(booking, started["paymentId"], outcome))
    await traveller.wait(minutes=60)
    await ask_about_payments(job(world))
    assert world.api.provider.looked_up == []


async def test_a_provider_that_is_down_is_asked_once_a_run(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    for _ in range(2):
        await traveller.pay(await traveller.book(trip))
    await traveller.wait(minutes=60)
    world.api.provider.fault = RuntimeError("down")
    await ask_about_payments(job(world))
    assert len(world.api.provider.looked_up) == 1
    await ask_about_payments(job(world))
    assert len(set(world.api.provider.looked_up)) == 2  # one bad payment does not block the rest


async def test_the_old_checkout_of_a_cancelled_date(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    booking, key = await traveller.book(trip), str(uuid4())
    assert (await traveller.send_payment(booking, key)).status_code == 201
    await set_date(world, trip.date["id"], status="cancelled")
    again = await traveller.send_payment(booking, key)
    assert problem(again)[:2] == (409, "departure_cancelled")


async def test_two_answers_with_one_id(world: World, trip: Trip, traveller: Traveller) -> None:
    """Some providers know a payment by one id only, whatever its state."""
    booking = await traveller.book(trip)
    started = await traveller.pay(booking)
    seen = []
    for outcome in ("pending", "paid", "paid"):
        message = news(booking, started["paymentId"], outcome) | {"id": "transaction-1"}
        world.api.provider.found = Event.model_validate(message)
        await world.api.client.post(f"/api/v1/payments/{started['paymentId']}/return", json={})
        seen.append((await payment(world, started))[0])
    assert seen == ["pending", "succeeded", "succeeded"]


async def test_no_way_around_the_service_token(world: World) -> None:
    path = "/api/v1/payments/webhooks/return"
    answer = await world.api.client.post(path, json={}, headers={"X-BFF-Key": ""})
    assert answer.status_code == 401


async def test_slow_answers_do_not_keep_seats(
    world: World, trip: Trip, traveller: Traveller, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(jobs, "ASKING_S", 0.2)
    other = await make_trip(world)
    for each in (trip, other):
        await traveller.pay(await traveller.book(each))
    await traveller.wait(minutes=30)

    async def slow(reference: str) -> None:
        await asyncio.sleep(3)

    monkeypatch.setattr(world.api.provider, "lookup", slow)
    async with asyncio.timeout(2.5):
        assert await expire_bookings(job(world)) == 2


async def test_leaving_forgets_what_the_return_address_said(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    started = await traveller.pay(await traveller.book(trip))
    path = f"/api/v1/payments/{started['paymentId']}/return"
    await world.api.client.post(path, json={"payer": "Asha"})
    gone = await traveller.call("DELETE", "auth/me", {"password": traveller.visitor.password})
    assert gone.status_code == 204
    (row,) = await rows(world, "SELECT return_params FROM payments")
    assert row["return_params"] is None


async def test_nothing_is_kept_after_leaving(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    """The provider sends the other tab back when the account is gone."""
    started = await traveller.pay(await traveller.book(trip))
    gone = await traveller.call("DELETE", "auth/me", {"password": traveller.visitor.password})
    assert gone.status_code == 204
    path = f"/api/v1/payments/{started['paymentId']}/return"
    back = await world.api.client.post(path, json={"payer": "Asha"})
    assert back.status_code == 200
    (row,) = await rows(
        world,
        "SELECT return_params, lead_country FROM payments"
        " JOIN bookings ON bookings.id = payments.booking_id",
    )
    assert (row["return_params"], row["lead_country"]) == (None, "ZZ")


async def test_late_money_while_the_account_is_deleted(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    """Both need the booking and its payment: the booking comes first for everyone."""
    booking = await traveller.book(trip)
    started = await traveller.pay(booking)
    await traveller.call("POST", f"bookings/{booking['bookingNumber']}/cancel")
    async with holding(world, "bookings", booking["id"]) as conn:
        leaving = asyncio.ensure_future(
            traveller.call("DELETE", "auth/me", {"password": traveller.visitor.password})
        )
        await blocked(world, 1)
        free = "SELECT 1 FROM payments WHERE id = :id FOR UPDATE NOWAIT"
        await conn.execute(text(free), {"id": started["paymentId"]})
        # The money arrives in that moment: the person is still needed for the refund.
        paid = "UPDATE payments SET status = 'succeeded', verified_at = now() WHERE id = :id"
        await conn.execute(text(paid), {"id": started["paymentId"]})
    assert (await leaving).status_code == 204
    (row,) = await rows(world, "SELECT lead_email FROM bookings")
    assert row["lead_email"] == LEAD["email"]


async def test_one_bad_payment_does_not_cost_others_their_seats(
    world: World, trip: Trip, traveller: Traveller, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second = sorted((trip, await make_trip(world)), key=lambda each: str(each.date["id"]))
    bad = await traveller.pay(await traveller.book(first))
    booking = await traveller.book(second, 3)
    started = await traveller.pay(booking)
    message = Event.model_validate(news(booking, started["paymentId"], "paid"))

    async def lookup(reference: str) -> Event:
        if reference == f"MOCK-{bad['paymentId']}":
            raise RuntimeError
        return message

    monkeypatch.setattr(world.api.provider, "lookup", lookup)
    await traveller.wait(minutes=30)
    assert await expire_bookings(job(world)) == 1
    assert await seats(world, second.date["id"]) == (0, 3)


async def test_the_log_leads_to_the_message(world: World, trip: Trip, traveller: Traveller) -> None:
    booking = await traveller.book(trip)
    started = await traveller.pay(booking)
    unknown = news(booking, str(uuid4()), "paid")
    wrong = news(booking, started["paymentId"], "paid") | {"amount": 1}
    with captured_logs() as logs:
        await webhook(world, unknown)
        await webhook(world, wrong)
    found = [log for log in logs if log["event"] in {"payment_unknown", "payment_mismatch"}]
    stored = await rows(world, "SELECT id FROM payment_events ORDER BY id")
    assert {(log["outcome"], log["event_row"]) for log in found} == {
        ("paid", str(row["id"])) for row in stored
    }
    assert len(found) == 2


@pytest.mark.parametrize("first", ["money", "expiry"])
async def test_who_reaches_the_date_first_wins(
    world: World, trip: Trip, traveller: Traveller, first: str
) -> None:
    booking = await traveller.book(trip, 3)
    started = await traveller.pay(booking)
    await traveller.wait(minutes=30)
    message = news(booking, started["paymentId"], "paid")
    async with holding(world, "departures", trip.date["id"]):
        both = {"money": webhook(world, message), "expiry": expire_bookings(job(world))}
        tasks = [asyncio.ensure_future(both.pop(first))]
        await blocked(world, 1)
        tasks.append(asyncio.ensure_future(both.popitem()[1]))
        await blocked(world, 2)
    await asyncio.gather(*tasks)
    (row,) = await rows(world, "SELECT status FROM bookings")
    won = first == "money"
    assert row["status"] == ("pending_confirmation" if won else "expired")
    assert await refunds(world) == (0 if won else 1)
    assert await seats(world, trip.date["id"]) == ((0, 3) if won else (0, 0))
