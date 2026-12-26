"""Sample FAQs, pages and testimonials: drafts, so nobody takes them for real ones."""

import json
import shutil
from pathlib import Path

from sqlalchemy import text

from app.seed import SeedService
from tests.integration.conftest import Api
from tests.integration.test_seed import FOLDER, rows, seed

DRAFTS = json.loads((FOLDER / "drafts.json").read_text(encoding="utf-8"))
NAMED = {"faqs": "question", "pages": "title", "testimonials": "author_name"}


async def test_they_are_marked_drafts_that_visitors_never_see(media_api: Api) -> None:
    counts = await seed(media_api)
    for table, name in NAMED.items():
        found = await rows(media_api.db, f"SELECT * FROM {table}")  # noqa: S608
        assert counts[table] == len(found) == len(DRAFTS[table]) > 0
        for row in found:
            assert (row["status"], row["published_at"]) == ("draft", None)
            assert "sample" in row[name].lower()
    guests = await rows(media_api.db, "SELECT consent FROM testimonials")
    assert all(row["consent"] is None for row in guests)  # so none can be published
    for path in ("faqs", "pages", "pages/sample-about-us", "home"):
        answer = await media_api.client.get(f"/api/v1/public/{path}")
        assert "sample" not in answer.text.lower(), path


async def test_they_are_added_to_content_that_was_there_before(
    media_api: Api, tmp_path: Path
) -> None:
    older = tmp_path / "seed"
    shutil.copytree(FOLDER, older)
    (older / "drafts.json").unlink()
    async with media_api.db.sessionmaker() as session:
        first = await SeedService(session, media_api.services, older).load()
    assert not first.keys() & NAMED.keys()
    assert await seed(media_api) == {name: len(DRAFTS[name]) for name in NAMED}
    assert await seed(media_api) == {}


async def test_what_the_owner_did_with_them_stays(media_api: Api) -> None:
    await seed(media_api)
    async with media_api.db.engine.begin() as conn:
        await conn.execute(text("UPDATE pages SET title = 'Ours'"))
        await conn.execute(text("DELETE FROM faqs"))
    assert await seed(media_api) == {}
    assert {row["title"] for row in await rows(media_api.db, "SELECT title FROM pages")} == {"Ours"}
    assert await rows(media_api.db, "SELECT id FROM faqs") == []
