"""POST /admin/bookings/{id}/status: what the owner decides, and who hears about it."""

import asyncio
from typing import Any
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text

from tests.integration.booking_world import (
    Traveller,
    Trip,
    audited,
    blocked,
    end_holds,
    force_status,
    holding,
    news,
    rows,
    seats,
    set_date,
    webhook,
)
from tests.integration.conftest import ADMIN_EMAIL
from tests.integration.content_world import World

STATUSES = (
    "pending_payment",
    "pending_confirmation",
    "confirmed",
    "cancellation_requested",
    "cancelled",
    "declined",
    "expired",
)
ALLOWED = {
    ("pending_confirmation", "confirmed"),
    ("pending_confirmation", "declined"),
    ("confirmed", "cancelled"),
    ("cancellation_requested", "cancelled"),
    ("cancellation_requested", "confirmed"),
}


async def decide(world: World, booking_id: str, to: str, **more: Any) -> httpx.Response:
    if "version" not in more:
        more["version"] = (await world.call("GET", f"bookings/{booking_id}")).json()["version"]
    return await world.call("POST", f"bookings/{booking_id}/status", {"to": to} | more)


async def password_check_is_old(world: World) -> None:
    async with world.api.db.engine.begin() as conn:
        await conn.execute(
            text("UPDATE admin_sessions SET reauth_until = NULL, reauth_method = NULL")
        )


async def paid(world: World, traveller: Traveller, trip: Trip) -> dict[str, Any]:
    """A booking for three that waits for the owner; its emails are out."""
    booking = await traveller.book(trip, 3)
    payment = await traveller.pay(booking)
    assert (await webhook(world, news(booking, payment["paymentId"], "paid"))).status_code < 300
    await world.api.deliver()
    return booking | {"paymentId": payment["paymentId"]}


@pytest.mark.parametrize("old", STATUSES)
async def test_only_the_moves_of_the_owner_work(
    world: World, trip: Trip, traveller: Traveller, old: str
) -> None:
    booking = await traveller.book(trip, 3)
    await world.api.confirm_password()
    for new in STATUSES:
        await force_status(world, booking["id"], old)
        before = await seats(world, trip.date["id"])
        done = await decide(world, booking["id"], new)
        after = await seats(world, trip.date["id"])
        if (old, new) in ALLOWED:
            assert done.status_code == 200, (new, done.text)
            assert done.json()["status"] == new
            assert after == ((0, 3) if new == "confirmed" else (0, 0))
        else:
            assert (done.status_code, done.json()["code"]) == (409, "invalid_state"), new
            assert after == before


async def test_a_decision_is_shown_and_recorded_without_the_reason(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    booking = await paid(world, traveller, trip)
    before = (await world.call("GET", f"bookings/{booking['id']}")).json()
    done = await decide(world, booking["id"], "declined", reason="  The guide is ill. ")
    assert done.status_code == 200, done.text
    after = done.json()
    assert after["version"] == before["version"] + 1
    assert after["allowedTransitions"] == []
    assert after["amountPaid"] == before["amountPaid"]  # refunded at the provider
    assert [payment["status"] for payment in after["payments"]] == ["succeeded"]
    assert "guide is ill" not in done.text
    assert after == (await world.call("GET", f"bookings/{booking['id']}")).json()
    (row,) = await rows(world, "SELECT decision_reason FROM bookings")
    assert row["decision_reason"] == "The guide is ill."
    who, action, changes = (await audited(world))[-1]
    assert (who, action) == ("admin", "booking.decline")
    assert "guide is ill" not in str(changes)
    assert "guide is ill" not in (await world.call("GET", "audit-logs")).text


async def test_refusing_a_cancellation_clears_the_request(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    booking = await paid(world, traveller, trip)
    number = booking["bookingNumber"]
    assert (await decide(world, booking["id"], "confirmed")).status_code == 200
    for _ in range(2):  # and the traveller may ask again
        asked = await traveller.call(
            "POST", f"bookings/{number}/cancellation-request", {"reason": "Ill"}
        )
        assert asked.status_code == 200, asked.text
        done = await decide(world, booking["id"], "confirmed")
        assert done.status_code == 200, done.text
        assert "cancellationRequest" not in done.json()
        assert await seats(world, trip.date["id"]) == (0, 3)


async def test_only_cancelling_a_confirmed_booking_needs_the_password(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    booking = await traveller.book(trip, 3)
    await password_check_is_old(world)
    for old, new in ALLOWED - {("confirmed", "cancelled")}:
        await force_status(world, booking["id"], old)
        assert (await decide(world, booking["id"], new)).status_code == 200, (old, new)
    await force_status(world, booking["id"], "confirmed")
    # The version and the move are looked at first.
    stale = await decide(world, booking["id"], "cancelled", version=999)
    assert (stale.status_code, stale.json()["code"]) == (409, "version_conflict")
    wrong = await decide(world, booking["id"], "declined")
    assert (wrong.status_code, wrong.json()["code"]) == (409, "invalid_state")
    refused = await decide(world, booking["id"], "cancelled")
    assert (refused.status_code, refused.json()["code"]) == (403, "reauth_required")
    assert await seats(world, trip.date["id"]) == (0, 3)
    await world.api.confirm_password()
    assert (await decide(world, booking["id"], "cancelled")).status_code == 200


async def test_an_older_version_is_answered_with_the_newer_booking(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    booking = await paid(world, traveller, trip)
    late = await decide(world, booking["id"], "confirmed", version=1)
    assert (late.status_code, late.json()["code"]) == (409, "version_conflict")
    now = (await world.call("GET", f"bookings/{booking['id']}")).json()
    assert late.json()["current"] == now


async def test_a_hold_that_has_ended_is_not_decided(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    booking = await traveller.book(trip, 3)
    await end_holds(world)
    late = await decide(world, booking["id"], "confirmed", version=booking["version"])
    assert (late.status_code, late.json()["code"]) == (409, "invalid_state")
    stale = await decide(world, booking["id"], "confirmed", version=99)
    assert stale.json()["current"]["status"] == "expired"
    assert await seats(world, trip.date["id"]) == (3, 0)


async def test_nothing_is_confirmed_on_a_cancelled_date(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    booking = await paid(world, traveller, trip)
    await set_date(world, trip.date["id"], status="cancelled")
    refused = await decide(world, booking["id"], "confirmed")
    assert (refused.status_code, refused.json()["code"]) == (409, "departure_cancelled")
    assert (await decide(world, booking["id"], "declined")).status_code == 200


@pytest.mark.parametrize(
    ("body", "path"),
    [
        ({"version": 1}, "to"),
        ({"to": "confirmed"}, "version"),
        ({"to": "paid", "version": 1}, "to"),
        ({"to": "confirmed", "version": 1, "reason": "x" * 501}, "reason"),
        ({"to": "confirmed", "version": 1, "paidAmount": 1}, "paidAmount"),
    ],
)
async def test_bad_bodies(world: World, body: dict[str, Any], path: str) -> None:
    refused = await world.call("POST", f"bookings/{uuid4()}/status", body)
    assert refused.status_code == 422
    assert [field["path"] for field in refused.json()["fields"]] == [path]


async def test_unknown_bookings_and_other_people(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    assert (await decide(world, str(uuid4()), "confirmed", version=1)).status_code == 404
    booking = await traveller.book(trip)
    body = {"to": "cancelled", "version": 1}
    path = f"admin/bookings/{booking['id']}/status"
    assert (await traveller.call("POST", path, body)).status_code in {401, 403}


async def both(world: World, trip: Trip, first: Any, second: Any) -> tuple[Any, Any]:
    """Two requests for the same date; the first one gets its lock first."""
    async with holding(world, "departures", trip.date["id"]):
        one = asyncio.create_task(first)
        await blocked(world, 1)
        two = asyncio.create_task(second)
        await blocked(world, 2)
    return await one, await two


@pytest.mark.parametrize("owner_first", [True, False])
async def test_the_owner_cancels_while_the_traveller_asks_to(
    world: World, trip: Trip, traveller: Traveller, owner_first: bool
) -> None:
    booking = await paid(world, traveller, trip)
    version = (await decide(world, booking["id"], "confirmed")).json()["version"]
    await world.api.confirm_password()
    owner = decide(world, booking["id"], "cancelled", version=version)
    path = f"bookings/{booking['bookingNumber']}/cancellation-request"
    guest = traveller.call("POST", path, {"reason": "Ill"})
    won, lost = await both(world, trip, *((owner, guest) if owner_first else (guest, owner)))
    assert (won.status_code, lost.status_code) == (200, 409)
    assert lost.json()["code"] == ("invalid_state" if owner_first else "version_conflict")
    status = "cancelled" if owner_first else "cancellation_requested"
    assert (await traveller.read(booking["bookingNumber"]))["status"] == status
    assert await seats(world, trip.date["id"]) == ((0, 0) if owner_first else (0, 3))


@pytest.mark.parametrize("order", [("confirmed", "declined"), ("declined", "confirmed")])
async def test_two_decisions_at_once(
    world: World, trip: Trip, traveller: Traveller, order: tuple[str, str]
) -> None:
    booking = await paid(world, traveller, trip)
    version = (await world.call("GET", f"bookings/{booking['id']}")).json()["version"]
    requests = [decide(world, booking["id"], to, version=version) for to in order]
    won, lost = await both(world, trip, *requests)
    assert (won.status_code, lost.status_code) == (200, 409)
    assert (lost.json()["code"], lost.json()["current"]["status"]) == ("version_conflict", order[0])
    assert await seats(world, trip.date["id"]) == ((0, 3) if order[0] == "confirmed" else (0, 0))
    assert len([m for m in await world.api.deliver() if m.to == traveller.visitor.email]) == 1


@pytest.mark.parametrize("money_first", [True, False])
async def test_more_money_arrives_while_the_owner_declines(
    world: World, trip: Trip, traveller: Traveller, money_first: bool
) -> None:
    booking = await traveller.book(trip, 3)
    old, new = await traveller.pay(booking), await traveller.pay(booking)
    assert (await webhook(world, news(booking, new["paymentId"], "paid"))).status_code < 300
    await world.api.deliver()
    version = (await world.call("GET", f"bookings/{booking['id']}")).json()["version"]
    money = webhook(world, news(booking, old["paymentId"], "paid"))
    owner = decide(world, booking["id"], "declined", version=version)
    results = await both(world, trip, *((money, owner) if money_first else (owner, money)))
    assert all(result.status_code < 300 for result in results)
    assert await seats(world, trip.date["id"]) == (0, 0)
    found = await rows(world, "SELECT result FROM payment_events ORDER BY received_at, id")
    assert sorted(row["result"] for row in found) == ["applied", "refund_needed"]
    # Both payments go back: one email for each to the owner, with its own reference.
    owner_mail = [m for m in await world.api.deliver() if m.to == ADMIN_EMAIL]
    assert len(owner_mail) == 2
    for payment in (old, new):
        assert sum(f"MOCK-{payment['paymentId']}" in m.text for m in owner_mail) == 1


@pytest.mark.parametrize(
    ("old", "new", "subject", "says", "refund"),
    [
        ("pending_confirmation", "confirmed", "is confirmed", "confirmed", False),
        ("pending_confirmation", "declined", "We cannot confirm", "money back", True),
        ("confirmed", "cancelled", "is cancelled", "money back", True),
        ("cancellation_requested", "cancelled", "is cancelled", "money back", True),
        ("cancellation_requested", "confirmed", "stays confirmed", "not cancel", False),
    ],
)
async def test_who_gets_which_email(  # noqa: PLR0913, PLR0917  # one row of the table
    world: World,
    trip: Trip,
    traveller: Traveller,
    old: str,
    new: str,
    subject: str,
    says: str,
    refund: bool,
) -> None:
    booking = await paid(world, traveller, trip)
    await force_status(world, booking["id"], old)
    await world.api.confirm_password()
    done = await decide(world, booking["id"], new, reason="Snow on the <b>pass</b>.")
    assert done.status_code == 200, done.text
    sent = await world.api.deliver()
    (to_guest,) = [mail for mail in sent if mail.to == traveller.visitor.email]
    assert subject in to_guest.subject
    assert booking["bookingNumber"] in to_guest.subject
    assert says in to_guest.text
    assert "Snow on the <b>pass</b>." in to_guest.text  # plain text, as it was written
    assert booking["snapshot"]["packageTitle"] in to_guest.text
    assert f"/account/bookings/{booking['bookingNumber']}" in to_guest.text
    assert "answer this email" not in to_guest.text  # the sender may be a no-reply address
    assert ("/contact" in to_guest.text) == (subject == "stays confirmed")
    to_owner = [mail for mail in sent if mail.to == ADMIN_EMAIL]
    assert len(to_owner) == int(refund)
    for mail in to_owner:
        assert mail.subject == f"Refund needed for {booking['bookingNumber']}"
        assert f"MOCK-{booking['paymentId']}" in mail.text
        total = booking["total"]
        assert f"{total['currency']} {total['amount'] // 100:,}.00" in mail.text
        assert "Snow" not in mail.text
    assert len(sent) == 1 + int(refund)
    assert await world.api.deliver() == []


async def test_an_email_without_a_reason_and_after_another_decision(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    booking = await paid(world, traveller, trip)
    await world.api.confirm_password()
    assert (await decide(world, booking["id"], "confirmed")).status_code == 200
    (first,) = await world.api.deliver()
    assert "tell you" not in first.text
    asked = await traveller.call(
        "POST", f"bookings/{booking['bookingNumber']}/cancellation-request", {"reason": "Ill"}
    )
    assert asked.status_code == 200
    assert (await decide(world, booking["id"], "confirmed", reason="Too late.")).status_code == 200
    again = await traveller.call(
        "POST", f"bookings/{booking['bookingNumber']}/cancellation-request", {"reason": "Ill"}
    )
    assert again.status_code == 200
    assert (await decide(world, booking["id"], "confirmed", reason="Snow.")).status_code == 200
    older, newer = await world.api.deliver()
    assert "Snow." not in older.text  # that reason belongs to the later decision
    assert "Snow." in newer.text


@pytest.mark.parametrize("refused", [False, True])
async def test_a_late_email_never_says_confirmed_after_the_cancellation(
    world: World,
    trip: Trip,
    traveller: Traveller,
    monkeypatch: pytest.MonkeyPatch,
    refused: bool,
) -> None:
    booking = await paid(world, traveller, trip)
    if refused:
        await force_status(world, booking["id"], "cancellation_requested")

    async def down(_message: Any) -> None:
        raise OSError

    with monkeypatch.context() as patch:
        patch.setattr(world.api.mailer, "send", down)
        assert (await decide(world, booking["id"], "confirmed")).status_code == 200
        assert await world.api.deliver() == []
    await world.api.confirm_password()
    assert (await decide(world, booking["id"], "cancelled")).status_code == 200
    world.api.clock.advance(minutes=3)  # the first email is due again
    sent = [m for m in await world.api.deliver() if m.to == traveller.visitor.email]
    assert ["is cancelled" in mail.subject for mail in sent] == [True]
    waiting = await rows(
        world,
        "SELECT kind FROM outbox_messages WHERE processed_at IS NULL AND kind = 'booking.decided'",
    )
    assert waiting == []


async def test_the_emails_go_out_at_once(
    world: World, trip: Trip, traveller: Traveller, monkeypatch: pytest.MonkeyPatch
) -> None:
    booking = await paid(world, traveller, trip)
    kicked: list[Any] = []

    async def kick(queue: Any) -> None:
        kicked.append(queue)

    monkeypatch.setattr("app.modules.bookings.admin_router.kick_relay", kick, raising=False)
    assert (await decide(world, booking["id"], "confirmed", version=99)).status_code == 409
    assert kicked == []
    assert (await decide(world, booking["id"], "confirmed")).status_code == 200
    assert len(kicked) == 1


async def test_a_traveller_whose_account_is_gone_still_hears_about_the_trip(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    booking = await paid(world, traveller, trip)
    left = await traveller.call("DELETE", "auth/me", {"password": traveller.visitor.password})
    assert left.status_code == 204
    await world.api.deliver()
    assert (await decide(world, booking["id"], "declined")).status_code == 200
    sent = await world.api.deliver()
    (mail,) = [m for m in sent if m.to == booking["leadTraveller"]["email"]]
    assert "/account/" not in mail.text  # they cannot sign in any more
