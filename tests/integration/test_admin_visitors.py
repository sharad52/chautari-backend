"""/admin/visitors: finding, helping and disabling visitors."""

import asyncio
from typing import Any
from uuid import uuid4

import httpx
import pytest
from sqlalchemy import text

from tests.integration.booking_world import (
    Traveller,
    Trip,
    another_traveller,
    blocked,
    counted_queries,
    holding,
    news,
    rows,
    seats,
    webhook,
)
from tests.integration.conftest import make_verified_visitor
from tests.integration.content_world import World

SUMMARY = {
    "id",
    "fullName",
    "email",
    "country",
    "status",
    "bookingCount",
    "createdAt",
    "lastLoginAt",
}


async def listed(world: World, **params: Any) -> list[str]:
    found = await world.call("GET", "visitors", **params)
    assert found.status_code == 200, found.text
    page = found.json()
    assert page["total"] == len(page["items"])
    return [item["email"].split("@")[0] for item in page["items"]]


async def rename(world: World, email: str, name: str) -> None:
    async with world.api.db.engine.begin() as conn:
        await conn.execute(
            text("UPDATE visitors SET full_name = :name WHERE email = :email"),
            {"name": name, "email": f"{email}@example.com"},
        )


async def disable(world: World, visitor_id: str) -> httpx.Response:
    await world.api.confirm_password()
    return await world.call("POST", f"visitors/{visitor_id}/disable")


async def password_check_is_old(world: World) -> None:
    async with world.api.db.engine.begin() as conn:
        await conn.execute(
            text("UPDATE admin_sessions SET reauth_until = NULL, reauth_method = NULL")
        )


async def about_visitors(world: World) -> list[dict[str, Any]]:
    return await rows(
        world,
        "SELECT action, entity_id, changes FROM audit_logs"
        " WHERE entity_type = 'visitor' AND actor_type = 'admin' ORDER BY id",
    )


async def test_the_list_has_little_and_the_detail_the_phone(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    first = await traveller.book(trip)
    world.api.clock.advance(seconds=1)
    second = await traveller.book(trip)
    page = (await world.call("GET", "visitors")).json()
    (item,) = page["items"]
    assert set(item) <= SUMMARY
    assert SUMMARY - set(item) <= {"lastLoginAt"}
    assert (item["email"], item["status"], item["bookingCount"]) == (
        traveller.visitor.email,
        "active",
        2,
    )
    detail = await world.call("GET", f"visitors/{item['id']}")
    assert detail.json() == item | {
        "phone": "+9779800000000",
        "bookingNumbers": [second["bookingNumber"], first["bookingNumber"]],
    }


async def test_who_is_listed(world: World, api: Any) -> None:
    await make_verified_visitor(api, "asha@example.com")
    world.api.clock.advance(seconds=1)
    gone = await make_verified_visitor(api, "gone@example.com")
    world.api.clock.advance(seconds=1)
    waiting = {
        "fullName": "Zoë Ångström",
        "email": "zoe@example.com",
        "phone": "+4670000000",
        "country": "SE",
        "password": "a long visitor pass phrase",
        "acceptTerms": True,
        "termsVersion": "2026-12",
    }
    assert (await api.client.post("/api/v1/auth/signup", json=waiting)).status_code == 202
    left = await api.client.request(
        "DELETE", "/api/v1/auth/me", json={"password": gone.password}, headers=gone.auth
    )
    assert left.status_code == 204
    assert await listed(world) == ["zoe", "asha"]  # also one who has not verified the email
    assert (await world.call("GET", f"visitors/{gone.id}")).status_code == 404
    for action in ("disable", "enable"):
        await world.api.confirm_password()
        answer = await world.call("POST", f"visitors/{gone.id}/{action}")
        assert answer.status_code == 404


async def test_search_filter_and_order(world: World, api: Any) -> None:
    made = {}
    for email, name in (("a", "maya Rai"), ("b", "Asha Rai"), ("c", "Björn 100%_O'Neil")):
        made[email] = await make_verified_visitor(api, f"{email}@example.com")
        await rename(world, email, name)
        world.api.clock.advance(seconds=1)
    assert await listed(world) == ["c", "b", "a"]
    assert await listed(world, sort="fullName") == ["b", "c", "a"]
    assert await listed(world, q="RAI") == ["b", "a"]
    assert await listed(world, q="B@example") == ["b"]
    assert await listed(world, q="o'neil björn") == ["c"]
    for q in ("%", "_"):
        assert await listed(world, q=q) == ["c"]
    for q in ("\\", "'; --", "+977", "x" * 100):
        assert await listed(world, q=q) == [], q
    assert (await disable(world, made["b"].id)).status_code == 200
    assert await listed(world, status="disabled") == ["b"]
    assert await listed(world, status="active") == ["c", "a"]
    seen = []
    for page in (1, 2, 3):
        found = await world.call("GET", "visitors", sort="fullName", page=page, pageSize=1)
        seen += [item["email"][0] for item in found.json()["items"]]
    assert seen == ["b", "c", "a"]


async def test_a_longer_list_needs_no_more_queries(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    await traveller.book(trip)
    with counted_queries(world) as few:
        await listed(world)
    guest = await another_traveller(world.api, "guest")
    await guest.book(trip)
    await another_traveller(world.api, "other")
    with counted_queries(world) as more:
        await listed(world)
    assert len(more) == len(few) > 0


@pytest.mark.parametrize(
    "params", [{"sort": "-fullName"}, {"status": "deleted"}, {"q": ""}, {"phone": "1"}]
)
async def test_an_unknown_filter_is_refused(world: World, params: dict[str, Any]) -> None:
    assert (await world.call("GET", "visitors", **params)).status_code == 422


async def test_disabling_ends_everything_and_says_nothing(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    visitor, client = traveller.visitor, world.api.client
    booking = await traveller.book(trip, 3)
    asked = await client.post("/api/v1/auth/forgot-password", json={"email": visitor.email})
    assert asked.status_code == 202
    (mail,) = await world.api.deliver()
    token = mail.text.split("#token=", 1)[1].split()[0]

    done = await disable(world, visitor.id)
    assert done.status_code == 200, done.text
    assert set(done.json()) <= SUMMARY
    assert done.json()["status"] == "disabled"
    assert await world.api.deliver() == []  # no email about it (Q7)

    assert (await traveller.call("GET", "bookings")).status_code == 401
    renewed = await client.post(
        "/api/v1/auth/refresh", json={"refreshToken": visitor.refresh_token}
    )
    assert renewed.status_code == 401
    right = {"email": visitor.email, "password": visitor.password}
    wrong = {"email": visitor.email, "password": "not the right pass phrase"}
    answers = [await client.post("/api/v1/auth/login", json=body) for body in (right, wrong)]
    told = [{k: v for k, v in a.json().items() if k != "requestId"} for a in answers]
    assert [a.status_code for a in answers] == [401, 401]
    assert told[0] == told[1]
    reset = await client.post(
        "/api/v1/auth/reset-password", json={"token": token, "password": "another pass phrase 1"}
    )
    assert reset.status_code in {400, 401, 409, 410, 422}
    again = await client.post("/api/v1/auth/forgot-password", json={"email": visitor.email})
    assert again.status_code == 202
    assert await world.api.deliver() == []
    # What was booked is not touched: it runs out by itself, or goes on if it was paid.
    assert (await world.call("GET", f"bookings/{booking['id']}")).json()["status"] == (
        "pending_payment"
    )

    enabled = await world.call("POST", f"visitors/{visitor.id}/enable")
    assert (enabled.status_code, enabled.json()["status"]) == (200, "active")
    assert (await traveller.call("GET", "bookings")).status_code == 401  # old sessions stay ended
    assert (await client.post("/api/v1/auth/login", json=right)).status_code == 200


async def test_a_paid_booking_of_a_disabled_visitor_goes_on(
    world: World, trip: Trip, traveller: Traveller
) -> None:
    booking = await traveller.book(trip, 3)
    payment = await traveller.pay(booking)
    assert (await disable(world, traveller.visitor.id)).status_code == 200
    assert (await webhook(world, news(booking, payment["paymentId"], "paid"))).status_code < 300
    shown = (await world.call("GET", f"bookings/{booking['id']}")).json()
    assert shown["status"] == "pending_confirmation"
    assert await seats(world, trip.date["id"]) == (0, 3)


async def test_only_disabling_needs_the_password_and_each_is_recorded_once(
    world: World, traveller: Traveller
) -> None:
    visitor_id = traveller.visitor.id
    await password_check_is_old(world)
    refused = await world.call("POST", f"visitors/{visitor_id}/disable")
    assert (refused.status_code, refused.json()["code"]) == (403, "reauth_required")
    assert (await traveller.call("GET", "bookings")).status_code == 200
    assert (await world.call("POST", f"visitors/{visitor_id}/enable")).status_code == 200
    assert await about_visitors(world) == []  # nothing changed
    for _ in range(2):
        assert (await disable(world, visitor_id)).status_code == 200
    await password_check_is_old(world)
    for _ in range(2):
        assert (await world.call("POST", f"visitors/{visitor_id}/enable")).status_code == 200
    entries = await about_visitors(world)
    assert [entry["action"] for entry in entries] == ["visitor.disable", "visitor.enable"]
    assert {entry["entity_id"] for entry in entries} == {visitor_id}
    assert traveller.visitor.email not in str(entries)


async def test_unknown_actions_visitors_and_other_people(
    world: World, traveller: Traveller
) -> None:
    await world.api.confirm_password()
    visitor_id = traveller.visitor.id
    assert (await world.call("POST", f"visitors/{visitor_id}/delete")).status_code in {404, 422}
    assert (await world.call("GET", f"visitors/{uuid4()}")).status_code == 404
    assert (await world.call("POST", f"visitors/{uuid4()}/disable")).status_code == 404
    for method, path in (
        ("GET", "visitors"),
        ("GET", f"visitors/{visitor_id}"),
        ("POST", f"visitors/{visitor_id}/disable"),
    ):
        assert (await traveller.call(method, f"admin/{path}")).status_code == 403


@pytest.mark.parametrize("what", ["book", "refresh", "login"])
async def test_disabled_in_the_middle_of_something(
    world: World, trip: Trip, traveller: Traveller, what: str
) -> None:
    """Whoever comes first: afterwards nobody is signed in and no new booking appears."""
    visitor, client = traveller.visitor, world.api.client
    quote = await traveller.quote(trip)
    await world.api.confirm_password()
    async with holding(world, "visitors", visitor.id):
        stop = asyncio.create_task(world.call("POST", f"visitors/{visitor.id}/disable"))
        await blocked(world, 1)
        if what == "book":
            other = asyncio.create_task(traveller.send_booking(quote))
        elif what == "refresh":
            body = {"refreshToken": visitor.refresh_token}
            other = asyncio.create_task(client.post("/api/v1/auth/refresh", json=body))
        else:
            body = {"email": visitor.email, "password": visitor.password}
            other = asyncio.create_task(client.post("/api/v1/auth/login", json=body))
        await (asyncio.wait([other], timeout=5) if what == "refresh" else blocked(world, 2))
    assert (await stop).status_code == 200
    answer = await other
    if what == "refresh" and answer.status_code == 200:
        visitor.access_token = answer.json()["accessToken"]
    else:
        assert answer.status_code == 401
    assert (await traveller.call("GET", "bookings")).status_code == 401
    assert await rows(world, "SELECT id FROM bookings") == []
