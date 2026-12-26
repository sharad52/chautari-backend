"""`chautari seed` and `chautari site:init`: the frontend's test data in our tables."""

import asyncio
import json
import os
from datetime import timedelta
from pathlib import Path
from typing import Any

import httpx
import pytest
from sqlalchemy import text
from typer.testing import CliRunner, Result

from app.cli import app as cli
from app.core.config import Settings
from app.core.dates import nepal_date
from app.core.db import Database
from app.seed import SeedService
from tests.helpers import database_url_with_password
from tests.integration.conftest import Api
from tests.integration.content_data import make_media

FOLDER = Path(__file__).parents[2] / "seed"
CONTENT: dict[str, Any] = json.loads((FOLDER / "content.json").read_text(encoding="utf-8"))
SAMPLES: dict[str, Any] = json.loads((FOLDER / "bookings.json").read_text(encoding="utf-8"))
REGIONS = len(CONTENT["siteSettings"]["regions"])
HERO = "f8c7eedc-5486-466a-829b-9be92cc59547"
TABLES = (
    "media",
    "media_uses",
    "routes",
    "destinations",
    "guides",
    "guide_destinations",
    "packages",
    "package_guides",
    "departures",
    "regions",
    "site_settings",
    "homepage_sections",
    "audit_logs",
    "visitors",
    "quotes",
    "bookings",
    "payments",
    "faqs",
    "pages",
    "testimonials",
)


async def seed(api: Api) -> dict[str, int]:
    async with api.db.sessionmaker() as session:
        return await SeedService(session, api.services, FOLDER).load()


async def start_site(api: Api) -> None:
    async with api.db.sessionmaker() as session:
        await SeedService(session, api.services, FOLDER).start_site()


async def rows(db: Database, query: str) -> list[dict[str, Any]]:
    async with db.engine.connect() as conn:
        return [dict(row) for row in (await conn.execute(text(query))).mappings()]


async def everything(db: Database) -> dict[str, list[str]]:
    return {
        table: sorted(str(row) for row in await rows(db, f"SELECT * FROM {table}"))  # noqa: S608
        for table in TABLES
    }


async def test_every_record_is_loaded(media_api: Api) -> None:
    api = media_api
    counts = await seed(api)
    names = ("media", "routes", "destinations", "guides", "packages", "departures")
    samples = {"visitors": 2, "bookings": 8, "faqs": 4, "pages": 2, "testimonials": 2}
    assert counts == {name: len(CONTENT[name]) for name in names} | samples
    for table in names:
        found = await rows(api.db, f"SELECT id::text, version FROM {table}")  # noqa: S608
        assert {row["id"] for row in found} == {item["id"] for item in CONTENT[table]}, table
        assert {row["version"] for row in found} == {1}, table
    for table in names[1:5]:
        found = await rows(
            api.db,
            f"SELECT DISTINCT status, created_by, published_at IS NULL AS never FROM {table}",  # noqa: S608
        )
        assert found == [{"status": "published", "created_by": None, "never": False}], table
    assert len(await rows(api.db, "SELECT 1 FROM regions")) == REGIONS
    assert len(await rows(api.db, "SELECT 1 FROM homepage_sections")) == 9
    (entry,) = await rows(api.db, "SELECT * FROM audit_logs")
    assert (entry["action"], entry["actor_type"]) == ("content.seed", "system")


async def test_visitors_see_what_the_file_says(media_api: Api) -> None:
    api = media_api
    await seed(api)

    async def read(path: str) -> Any:
        found = await api.client.get(f"/api/v1/public/{path}")
        assert found.status_code == 200, found.text
        return found.json()

    routes = {route["id"]: route["days"] for route in CONTENT["routes"]}
    same = ("name", "summary", "description", "difficulty", "typicalDays", "permits", "popularity")
    for item in CONTENT["destinations"]:
        found = await read(f"destinations/{item['slug']}")
        assert {key: found[key] for key in same} == {key: item[key] for key in same}
        assert [day["title"] for day in found["route"]] == [
            day["title"] for day in routes[item["referenceRouteId"]]
        ]
        assert (found["coverImage"] is None) == (item["coverImage"] is None)
    shared = ("title", "durationDays", "pricePerPerson", "groupSize", "guideIds", "included")
    for item in CONTENT["packages"]:
        found = await read(f"packages/{item['slug']}")
        assert {key: found[key] for key in shared} == {key: item[key] for key in shared}
    for item in CONTENT["guides"]:
        found = await read(f"guides/{item['slug']}")
        assert found["destinationIds"] == item["destinationIds"]
    settings = await read("site-settings")
    assert settings["siteName"] == CONTENT["siteSettings"]["siteName"]
    assert settings["pageVideos"] == CONTENT["siteSettings"]["pageVideos"]
    sections = await read("homepage")
    assert [section["type"] for section in sections] == [
        section["type"]
        for section in sorted(CONTENT["homepage"], key=lambda section: section["position"])
        if section["visible"]
    ]
    async with httpx.AsyncClient() as visitor:  # the photo itself, from the bucket
        photo = await visitor.get(sections[0]["data"]["image"]["url"])
    assert (photo.status_code, photo.headers["content-type"]) == (200, "image/jpeg")


async def test_dates_count_from_today_in_nepal(media_api: Api) -> None:
    api = media_api
    api.clock.advance(hours=13)  # 19:00 UTC: already tomorrow in Nepal
    today = nepal_date(api.clock.now())
    assert today != api.clock.now().date()
    await seed(api)
    found = await rows(api.db, "SELECT id::text, start_date, seats_booked, status FROM departures")
    wanted = {
        item["id"]: (
            today + timedelta(days=item["startOffsetDays"]),
            item["seatsBooked"],
            item["status"],
        )
        for item in CONTENT["departures"]
    }
    assert {r["id"]: (r["start_date"], r["seats_booked"], r["status"]) for r in found} == wanted


async def test_a_second_run_changes_nothing(media_api: Api) -> None:
    """Also when the owner has changed, and removed, some of it."""
    api = media_api
    await seed(api)
    async with api.db.engine.begin() as conn:
        for change in (
            "UPDATE guides SET name = 'Owner''s name', slug = 'other', version = 2 "
            "WHERE slug = 'pasang-l'",
            "DELETE FROM departures WHERE seats_booked = 0",
            "UPDATE site_settings SET version = 7",
        ):
            await conn.execute(text(change))
    before = await everything(api.db)
    api.clock.advance(days=3)
    assert await seed(api) == {}
    assert await everything(api.db) == before


async def test_two_runs_at_once_load_it_once(media_api: Api) -> None:
    results = await asyncio.gather(seed(media_api), seed(media_api))
    assert sorted(len(result) for result in results) == [0, 11]
    assert len(await rows(media_api.db, "SELECT 1 FROM audit_logs")) == 1


async def test_a_photo_the_owner_already_uploaded_is_used(media_api: Api) -> None:
    api = media_api
    mine = await make_media(api)
    async with api.db.engine.begin() as conn:
        await conn.execute(
            text("UPDATE media SET upload_sha256 = encode(sha256(:data), 'hex')"),
            {"data": (FOLDER / "photos/hero-machhapuchhre-sunrise.jpg").read_bytes()},
        )
    await seed(api)
    (hero,) = await rows(api.db, "SELECT data FROM homepage_sections WHERE type = 'hero'")
    assert hero["data"]["image"]["mediaId"] == mine
    assert len(await rows(api.db, "SELECT 1 FROM media")) == 3


async def test_the_site_alone_and_then_the_rest(media_api: Api) -> None:
    api = media_api
    await start_site(api)
    assert [row["id"] for row in await rows(api.db, "SELECT id::text FROM media")] == [HERO]
    assert len(await rows(api.db, "SELECT 1 FROM regions")) == REGIONS
    assert len(await rows(api.db, "SELECT 1 FROM homepage_sections")) == 9
    assert await rows(api.db, "SELECT 1 FROM destinations") == []
    assert [r["action"] for r in await rows(api.db, "SELECT action FROM audit_logs")] == [
        "site.init"
    ]
    assert (await seed(api))["media"] == 2
    assert len(await rows(api.db, "SELECT 1 FROM packages")) == 12


async def test_a_failed_seed_leaves_no_photos_behind(
    media_api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    storage = media_api.services.storage
    stored: list[str] = []
    put = storage.put

    async def noted(key: str, data: bytes, content_type: str) -> None:
        stored.append(key)
        await put(key, data, content_type)

    async def broken(*_: Any) -> None:
        raise RuntimeError

    monkeypatch.setattr(storage, "put", noted)
    monkeypatch.setattr("app.modules.catalog.service.PackageService.load", broken)
    with pytest.raises(RuntimeError):
        await seed(media_api)
    assert len(stored) == 3
    async with httpx.AsyncClient() as visitor:
        for key in stored:
            assert not (await visitor.get(storage.url(key))).is_success


# ---- the commands


@pytest.fixture
def environment(
    db: Database, migrated: Settings, storage_settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> pytest.MonkeyPatch:
    s3 = {k: v for k, v in storage_settings.model_dump().items() if k.startswith("s3_")}
    for name, value in (migrated.model_dump() | s3).items():
        if value is not None:
            plain = value.get_secret_value() if hasattr(value, "get_secret_value") else value
            monkeypatch.setenv(name.upper(), str(plain))
    monkeypatch.setenv("APP_ENV", "development")
    return monkeypatch


async def run(*args: str) -> Result:
    return await asyncio.to_thread(lambda: CliRunner().invoke(cli, list(args)))


@pytest.mark.usefixtures("storage")
async def test_the_seed_command(environment: pytest.MonkeyPatch, db: Database) -> None:
    first = await run("seed", "--from", str(FOLDER))
    assert first.exit_code == 0, first.output
    assert "12 packages" in first.output
    again = await run("seed", "--from", str(FOLDER))
    assert (again.exit_code, "nothing changed" in again.output) == (0, True)
    assert len(await rows(db, "SELECT 1 FROM packages")) == 12


@pytest.mark.usefixtures("storage")
async def test_site_init_works_once_anywhere(environment: pytest.MonkeyPatch, db: Database) -> None:
    environment.setenv("APP_ENV", "staging")
    refused = await run("seed", "--from", str(FOLDER))
    assert (refused.exit_code, "Refusing" in refused.output) == (1, True)
    first = await run("site:init", "--from", str(FOLDER))
    assert first.exit_code == 0, first.output
    before = await everything(db)
    again = await run("site:init", "--from", str(FOLDER))
    assert (again.exit_code, "already set up" in again.output) == (1, True)
    assert await everything(db) == before


async def test_an_address_in_use_is_explained(media_api: Api, environment: Any) -> None:
    api = media_api
    await start_site(api)
    async with api.db.engine.begin() as conn:
        await conn.execute(
            text(
                "INSERT INTO guides (id, slug, name, bio, languages, years_experience, "
                "availability, availability_note, contact, status, version, created_at, "
                "updated_at) VALUES (gen_random_uuid(), 'pasang-l', 'Mine', '', '[\"en\"]', 1, "
                "'available', '', '{}', 'draft', 1, now(), now())"
            )
        )
    result = await run("seed", "--from", str(FOLDER))
    assert result.exit_code == 1
    assert "already used" in result.output
    assert await rows(api.db, "SELECT 1 FROM destinations") == []  # all or nothing


async def test_a_wrong_database_password_is_explained(environment: pytest.MonkeyPatch) -> None:
    url = database_url_with_password(os.environ["DATABASE_URL"], "not-the-password")
    environment.setenv("DATABASE_URL", url)
    result = await run("site:init", "--from", str(FOLDER))
    assert result.exit_code == 1
    assert "The database did not answer as expected" in result.output
    assert "not-the-password" not in result.output
