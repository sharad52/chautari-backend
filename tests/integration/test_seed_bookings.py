"""The sample bookings of `chautari seed`."""

import json
from pathlib import Path
from typing import Any

from app.core.db import Database
from app.seed import SeedService
from tests.integration.conftest import Api
from tests.integration.test_seed import CONTENT, FOLDER, SAMPLES, everything, rows, seed

SEATS = "SELECT id::text, seats_held, seats_booked, version FROM departures ORDER BY id"


async def execute(db: Database, *statements: str) -> None:
    async with db.engine.begin() as conn:
        for statement in statements:
            await conn.exec_driver_sql(statement)


async def test_what_is_loaded(media_api: Api) -> None:
    api = media_api
    await seed(api)
    planned = {
        item["id"]: (item["seatsHeld"], item["seatsBooked"]) for item in CONTENT["departures"]
    }
    seats = {
        row["id"]: (row["seats_held"], row["seats_booked"]) for row in await rows(api.db, SEATS)
    }
    assert seats == planned  # the same seats are left as the content says
    found = await rows(
        api.db,
        "SELECT b.*, p.price_amount AS price, p.title, d.start_date FROM bookings b"
        " JOIN packages p ON p.id = b.package_id JOIN departures d ON d.id = b.departure_id"
        " ORDER BY b.booking_number",
    )
    assert [row["booking_number"] for row in found] == [
        item["bookingNumber"] for item in SAMPLES["bookings"]
    ]
    assert {row["status"] for row in found} == {
        "pending_confirmation",
        "confirmed",
        "cancellation_requested",
        "cancelled",
        "declined",
        "expired",
    }
    for row in found:
        assert row["price_amount"] == row["price"]
        assert row["total_amount"] == row["price"] * row["people"]
        assert (row["package_title"], row["departure_date"]) == (row["title"], row["start_date"])
        assert row["created_at"] <= api.clock.now()
    payments = await rows(
        api.db,
        "SELECT y.*, b.total_amount FROM payments y JOIN bookings b ON b.id = y.booking_id",
    )
    assert len(payments) == 9
    assert all(row["amount"] == row["total_amount"] for row in payments)


async def test_nobody_knows_the_passwords(media_api: Api) -> None:
    api = media_api
    await seed(api)
    visitors = await rows(api.db, "SELECT * FROM visitors ORDER BY id")
    assert [row["email"] for row in visitors] == ["anjali@example.com", "tom@example.com"]
    assert visitors[0]["password_hash"] != visitors[1]["password_hash"]
    assert "password" not in (FOLDER / "bookings.json").read_text(encoding="utf-8").lower()
    refused = await api.client.post(
        "/api/v1/auth/login", json={"email": "tom@example.com", "password": "a long password 1"}
    )
    assert refused.status_code == 401
    await api.client.post("/api/v1/auth/forgot-password", json={"email": "tom@example.com"})
    (email,) = await api.deliver()
    token = email.text.split("#token=")[1].split()[0]
    new = {"token": token, "password": "a long password 1"}
    assert (await api.client.post("/api/v1/auth/reset-password", json=new)).status_code == 204
    signed_in = await api.client.post(
        "/api/v1/auth/login", json={"email": "tom@example.com", "password": "a long password 1"}
    )
    assert signed_in.status_code == 200, signed_in.text
    headers = {"Authorization": f"Bearer {signed_in.json()['accessToken']}"}
    mine = await api.client.get("/api/v1/bookings", headers=headers)
    assert mine.json()["total"] == 3


async def test_content_that_was_there_before_gets_only_the_bookings(media_api: Api) -> None:
    api = media_api
    await seed(api)
    await execute(
        api.db,
        "DELETE FROM payments",
        "DELETE FROM bookings",
        "DELETE FROM quotes",
        "DELETE FROM visitors",
    )
    before = await rows(api.db, SEATS)
    assert await seed(api) == {"visitors": 2, "bookings": 8}
    assert await rows(api.db, SEATS) == before


async def test_nobody_books_a_trip_that_has_left(media_api: Api) -> None:
    """The content was loaded weeks ago, and only the bookings are new."""
    await seed(media_api)
    await execute(
        media_api.db,
        "DELETE FROM payments",
        "DELETE FROM bookings",
        "DELETE FROM quotes",
        "DELETE FROM visitors",
    )
    media_api.clock.advance(days=30)
    await seed(media_api)
    found = await rows(media_api.db, "SELECT departure_date, created_at FROM bookings")
    assert found
    assert all(row["created_at"].date() < row["departure_date"] for row in found)


async def test_dates_the_owner_changed_are_skipped(media_api: Api) -> None:
    api = media_api
    await seed(api)
    dates = {item["bookingNumber"]: item["departureId"] for item in SAMPLES["bookings"]}
    await execute(
        api.db,
        "DELETE FROM payments",
        "DELETE FROM bookings",
        "DELETE FROM quotes",
        "DELETE FROM visitors",
        f"DELETE FROM departures WHERE id = '{dates['HST-DEMA22']}'",  # noqa: S608
        f"UPDATE departures SET seats_booked = 3 WHERE id = '{dates['HST-DEMA23']}'",  # noqa: S608
        f"UPDATE departures SET status = 'cancelled' WHERE id = '{dates['HST-DEMA24']}'",  # noqa: S608
    )
    assert await seed(api) == {"visitors": 2, "bookings": 5}
    numbers = {row["booking_number"] for row in await rows(api.db, "SELECT * FROM bookings")}
    assert numbers == dates.keys() - {"HST-DEMA22", "HST-DEMA23", "HST-DEMA24"}


async def test_nothing_comes_back(media_api: Api) -> None:
    """Not after an account was deleted, nor for an address that is somebody's already."""
    api = media_api
    await seed(api)
    await execute(
        api.db,
        "DELETE FROM payments WHERE booking_id IN"
        " (SELECT id FROM bookings WHERE booking_number = 'HST-DEMA29')",
        "DELETE FROM bookings WHERE booking_number = 'HST-DEMA29'",
        "UPDATE visitors SET email = 'deleted@deleted.invalid', deleted_at = now()"
        " WHERE email = 'tom@example.com'",
    )
    before = await everything(api.db)
    assert await seed(api) == {}
    assert await everything(api.db) == before


async def test_an_address_that_is_taken(media_api: Api) -> None:
    api = media_api
    signup = {
        "email": "tom@example.com",
        "password": "a long password 1",
        "fullName": "Real Tom",
    } | {
        "phone": "+4915100000009",
        "country": "DE",
        "acceptTerms": True,
        "termsVersion": "2026-01",
    }
    made = await api.client.post("/api/v1/auth/signup", json=signup)
    assert made.status_code in {201, 202}, made.text
    counts = await seed(api)
    assert (counts["visitors"], counts["bookings"]) == (1, 5)
    owners = await rows(
        api.db, "SELECT DISTINCT v.email FROM bookings b JOIN visitors v ON v.id = b.visitor_id"
    )
    assert owners == [{"email": "anjali@example.com"}]


async def test_a_folder_without_bookings(media_api: Api, tmp_path: Path) -> None:
    (tmp_path / "content.json").write_text(json.dumps(CONTENT), encoding="utf-8")
    (tmp_path / "photos").symlink_to(FOLDER / "photos")
    async with media_api.db.sessionmaker() as session:
        counts: dict[str, Any] = await SeedService(session, media_api.services, tmp_path).load()
    assert "bookings" not in counts
