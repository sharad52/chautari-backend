"""The owner cancels a date that people have booked: who hears about it."""

from typing import Any

import pytest
from sqlalchemy import text

from app.core.mail import EmailMessage
from tests.integration.booking_world import (
    Traveller,
    Trip,
    another_traveller,
    force_status,
    news,
    rows,
    seats,
    webhook,
)
from tests.integration.conftest import ADMIN_EMAIL
from tests.integration.content_world import World


async def everything(world: World) -> list[EmailMessage]:
    """The first run makes one message for each person, the next one sends them."""
    return await world.api.deliver() + await world.api.deliver()


async def paid(world: World, traveller: Traveller, trip: Trip, people: int = 2) -> dict[str, Any]:
    booking = await traveller.book(trip, people)
    payment = await traveller.pay(booking)
    assert (await webhook(world, news(booking, payment["paymentId"], "paid"))).status_code < 300
    await world.api.deliver()
    return booking


async def change_date(world: World, trip: Trip, **changes: Any) -> None:
    await world.api.confirm_password()
    package = trip.package["id"]
    dates = (await world.call("GET", f"packages/{package}/departures")).json()
    dates = dates["items"] if isinstance(dates, dict) else dates
    (now,) = [item for item in dates if item["id"] == trip.date["id"]]
    body = {name: now[name] for name in ("startDate", "seatsTotal", "status", "version")} | changes
    done = await world.call("PATCH", f"departures/{trip.date['id']}", body)
    assert done.status_code == 200, done.text


async def test_travellers_who_paid_and_the_owner(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    guest = await another_traveller(world.api, "guest")
    unpaid = await another_traveller(world.api, "unpaid")
    one, two = await paid(world, traveller, trip), await paid(world, guest, trip, 3)
    waiting = await unpaid.book(trip, 2)
    await change_date(world, trip, status="cancelled")

    sent = await everything(world)
    assert sorted(mail.to for mail in sent) == sorted(
        [traveller.visitor.email, guest.visitor.email, ADMIN_EMAIL]
    )
    for booking, who in ((one, traveller), (two, guest)):
        (mail,) = [mail for mail in sent if mail.to == who.visitor.email]
        assert booking["bookingNumber"] in mail.subject
        assert "cancelled" in mail.subject
        assert booking["snapshot"]["packageTitle"] in mail.text
        assert "contact you" in mail.text
        assert "money back" not in mail.text  # the owner may offer another date
    (mail,) = [mail for mail in sent if mail.to == ADMIN_EMAIL]
    assert one["bookingNumber"] in mail.text
    assert two["bookingNumber"] in mail.text
    assert waiting["bookingNumber"] not in mail.text
    # The owner decides each booking; until then all of them stay as they are.
    found = await rows(world, "SELECT status FROM bookings ORDER BY status")
    assert [row["status"] for row in found] == [
        "pending_confirmation",
        "pending_confirmation",
        "pending_payment",
    ]
    assert await seats(world, trip.date["id"]) == (2, 5)
    assert await world.api.deliver() == []


async def test_other_changes_and_a_second_one_say_nothing(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    await paid(world, traveller, trip)
    await change_date(world, trip, seatsTotal=7)
    assert await world.api.deliver() == []
    await change_date(world, trip, status="cancelled")
    assert len(await everything(world)) == 2
    await change_date(world, trip, seatsTotal=6)  # it stays cancelled
    assert await world.api.deliver() == []


async def test_nobody_has_paid(world: World, trip: Trip, traveller: Traveller) -> None:
    await traveller.book(trip)
    await change_date(world, trip, status="cancelled")
    assert await world.api.deliver() == []


async def test_handling_the_news_twice_tells_nobody_twice(
    world: World, trip: Trip, traveller: Traveller, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The handler fails after it has added some messages: they are not kept."""
    await paid(world, traveller, trip)
    await change_date(world, trip, status="cancelled")

    async def broken(_session: Any) -> list[Any]:
        raise OSError

    with monkeypatch.context() as patch:
        patch.setattr("app.modules.bookings.emails.active_admin_ids", broken)
        assert await world.api.deliver() == []
    world.api.clock.advance(minutes=2)
    sent = await everything(world)
    assert sorted(mail.to for mail in sent) == sorted([traveller.visitor.email, ADMIN_EMAIL])


async def test_one_address_that_fails_stops_nobody_else(
    world: World, trip: Trip, traveller: Traveller, monkeypatch: pytest.MonkeyPatch
) -> None:
    guests = [await another_traveller(world.api, name) for name in ("ann", "ben")]
    for guest in (guests[0], traveller, guests[1]):
        await paid(world, guest, trip)
    await change_date(world, trip, status="cancelled")
    send = world.api.mailer.send

    async def refuse_one(message: Any) -> None:
        if message.to == traveller.visitor.email:
            raise OSError
        await send(message)

    with monkeypatch.context() as patch:
        patch.setattr(world.api.mailer, "send", refuse_one)
        sent = [mail.to for mail in await everything(world)]
    assert sorted(sent) == sorted([ADMIN_EMAIL, *(guest.visitor.email for guest in guests)])
    world.api.clock.advance(minutes=3)  # the address works again
    assert [mail.to for mail in await everything(world)] == [traveller.visitor.email]


async def test_a_booking_decided_in_the_meantime_is_not_announced(
    world: World, trip: Trip, traveller: Traveller, monkeypatch: pytest.MonkeyPatch
) -> None:
    booking = await paid(world, traveller, trip)
    await change_date(world, trip, status="cancelled")

    async def down(_message: Any) -> None:
        raise OSError

    with monkeypatch.context() as patch:
        patch.setattr(world.api.mailer, "send", down)
        await world.api.deliver()
        await world.api.deliver()
    await force_status(world, booking["id"], "cancelled")
    world.api.clock.advance(minutes=3)
    assert traveller.visitor.email not in [mail.to for mail in await world.api.deliver()]


async def test_a_deleted_account_is_reached_through_the_booking(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    booking = await paid(world, traveller, trip)
    async with world.api.db.engine.begin() as conn:
        await conn.execute(
            text("UPDATE bookings SET lead_email = 'lead@example.org', lead_name = 'Lea'")
        )
    left = await traveller.call("DELETE", "auth/me", {"password": traveller.visitor.password})
    assert left.status_code == 204
    await world.api.deliver()
    await change_date(world, trip, status="cancelled")
    sent = await everything(world)
    (mail,) = [mail for mail in sent if mail.to == "lead@example.org"]
    assert "Namaste Lea" in mail.text
    assert "/account/" not in mail.text
    assert booking["bookingNumber"] in mail.text


async def test_paying_after_the_date_was_cancelled(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    """They were at the checkout. Nobody promises to confirm what cannot be confirmed."""
    booking = await traveller.book(trip)
    payment = await traveller.pay(booking)
    await change_date(world, trip, status="cancelled")
    assert await everything(world) == []
    told = await webhook(world, news(booking, payment["paymentId"], "paid"))
    assert told.status_code < 300
    (mail,) = await everything(world)
    assert mail.to == traveller.visitor.email
    assert "We received your payment" in mail.text
    assert "cancel the date of your trip" in mail.text
    assert "contact you" in mail.text
    assert "confirm" not in mail.text


async def test_a_late_confirmation_is_not_sent_after_the_cancellation(
    world: World, trip: Trip, traveller: Traveller, monkeypatch: pytest.MonkeyPatch
) -> None:
    booking = await paid(world, traveller, trip)
    found = (await world.call("GET", f"bookings/{booking['id']}")).json()
    body = {"to": "confirmed", "version": found["version"]}
    done = await world.call("POST", f"bookings/{booking['id']}/status", body)
    assert done.status_code == 200, done.text

    async def down(_message: Any) -> None:
        raise OSError

    with monkeypatch.context() as patch:
        patch.setattr(world.api.mailer, "send", down)
        await world.api.deliver()
    await change_date(world, trip, status="cancelled")
    world.api.clock.advance(minutes=3)
    sent = [mail.subject for mail in await everything(world) if mail.to == traveller.visitor.email]
    assert sent == [f"The date of your booking {booking['bookingNumber']} is cancelled"]


async def test_tidying_up_a_date_that_is_over_tells_nobody(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    await paid(world, traveller, trip)
    async with world.api.db.engine.begin() as conn:
        await conn.execute(text("UPDATE departures SET start_date = start_date - 400"))
    await change_date(world, trip, status="cancelled")
    assert await everything(world) == []
