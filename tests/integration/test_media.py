"""/admin/media (MU-01 to MU-08)."""

import asyncio
from dataclasses import replace
from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ValidationFailedError
from app.core.ids import new_id
from app.modules.media.models import Media
from app.modules.media.service import UPLOADS, MediaUses
from tests.contract import expecting_a_failure
from tests.images import BLUE, RED, picture
from tests.integration.conftest import Api, EnrolledAdmin

URL = "/api/v1/admin/media"


async def upload(
    api: Api,
    admin: EnrolledAdmin,
    data: bytes | None = None,
    name: str = "annapurna.jpg",
    mime: str = "image/jpeg",
    **form: str,
) -> httpx.Response:
    files = {"file": (name, picture() if data is None else data, mime)}
    return await api.client.post(URL, files=files, data=form, headers=admin.auth)


async def uploaded(api: Api, admin: EnrolledAdmin, **options: Any) -> dict[str, Any]:
    response = await upload(api, admin, **options)
    assert response.status_code == 201, response.text
    result: dict[str, Any] = response.json()
    return result


async def use(api: Api, media_id: str, entity_id: str = "", title: str = "Langtang") -> str:
    entity_id = entity_id or str(new_id())
    async with api.db.sessionmaker() as session:
        await MediaUses(session, api.services.storage).set(
            "destination", entity_id, title, {"coverImage": UUID(media_id)}
        )
        await session.commit()
    return entity_id


async def public(url: str) -> httpx.Response:
    async with httpx.AsyncClient() as anyone:
        return await anyone.get(url)


async def test_upload_stores_a_clean_copy(media_api: Api, signed_in_admin: EnrolledAdmin) -> None:
    media = await uploaded(media_api, signed_in_admin, defaultAlt=" Sunrise ")
    assert media["usedBy"] == []
    assert (media["mimeType"], media["width"], media["height"]) == ("image/jpeg", 600, 400)
    assert (media["filename"], media["defaultAlt"]) == ("annapurna.jpg", "Sunrise")
    assert (media["credit"], media["version"]) == (None, 1)
    assert media["blurDataUrl"].startswith("data:image/webp")
    stored = await public(media["url"])
    assert (stored.status_code, stored.headers["content-type"]) == (200, "image/jpeg")
    assert len(stored.content) == media["bytes"]
    assert "annapurna" not in media["url"]
    found = await media_api.client.get(f"{URL}/{media['id']}", headers=signed_in_admin.auth)
    assert found.json() == media


async def test_the_content_decides_the_type_not_the_name_or_header(
    media_api: Api, signed_in_admin: EnrolledAdmin
) -> None:
    media = await uploaded(
        media_api, signed_in_admin, data=picture("PNG"), name="../..\\a b<c>.svg", mime="image/gif"
    )
    assert media["mimeType"] == "image/png"
    assert media["filename"] == "a-b-c-.svg"
    assert media["url"].endswith(".png")


@pytest.mark.parametrize(
    ("data", "form"),
    [
        (picture("GIF"), {}),
        (b"<svg/>", {}),
        (b"", {}),
        (picture(size=(300, 300)), {}),
        (None, {"defaultAlt": "x" * 201}),
        (None, {"defaultAlt": "<b>x</b>"}),
        (None, {"status": "published"}),
    ],
)
async def test_bad_uploads_are_422_and_store_nothing(
    media_api: Api, signed_in_admin: EnrolledAdmin, data: bytes | None, form: dict[str, str]
) -> None:
    response = await upload(media_api, signed_in_admin, data, **form)
    assert (response.status_code, response.json()["code"]) == (422, "validation")
    assert response.json()["fields"][0]["path"] == next(iter(form), "file")
    listed = await media_api.client.get(URL, headers=signed_in_admin.auth)
    assert listed.json()["total"] == 0


async def test_a_body_that_is_no_form_is_422(
    media_api: Api, signed_in_admin: EnrolledAdmin
) -> None:
    for content, kind in (
        (b"{}", "application/json"),
        (b"x", "multipart/form-data"),
        (b"--a\r\nbroken", "multipart/form-data; boundary=a"),
        (b"file=x", "application/x-www-form-urlencoded"),
    ):
        headers = signed_in_admin.auth | {"Content-Type": kind}
        response = await media_api.client.post(URL, content=content, headers=headers)
        assert (response.status_code, response.json()["code"]) == (422, "validation"), kind


@pytest.mark.parametrize("declared", [True, False])
async def test_more_than_ten_megabytes_is_413(
    media_api: Api, signed_in_admin: EnrolledAdmin, declared: bool
) -> None:
    head = b'--a\r\nContent-Disposition: form-data; name="file"; filename="a.jpg"\r\n\r\n'
    sent = 0

    async def body() -> Any:
        nonlocal sent
        yield head
        for _ in range(20):
            sent += 1
            yield b"\xff" * 1_048_576
        yield b"\r\n--a--\r\n"

    headers = signed_in_admin.auth | {"Content-Type": "multipart/form-data; boundary=a"}
    if declared:
        headers["Content-Length"] = str(len(head) + 20 * 1_048_576 + 9)
    response = await media_api.client.post(URL, content=body(), headers=headers)
    assert (response.status_code, response.json()["code"]) == (413, "payload_too_large")


async def test_a_file_just_over_the_limit_is_413(
    media_api: Api, signed_in_admin: EnrolledAdmin
) -> None:
    data = picture() + b"\x00" * (10 * 1_048_576 + 1 - len(picture()))
    assert (await upload(media_api, signed_in_admin, data)).status_code == 413


async def test_the_larger_limit_is_for_uploads_only(
    media_api: Api, signed_in_admin: EnrolledAdmin
) -> None:
    big = b"x" * 2_000_000
    for path in (f"{URL}/{new_id()}", "/api/v1/admin/auth/login"):
        response = await media_api.client.post(path, content=big, headers=signed_in_admin.auth)
        assert response.status_code == 413


async def test_an_upload_without_a_session_is_refused_unread(media_api: Api) -> None:
    response = await media_api.client.post(URL, files={"file": ("a.jpg", b"x", "image/jpeg")})
    assert response.status_code == 401


async def test_the_same_file_twice_is_one_item(
    media_api: Api, signed_in_admin: EnrolledAdmin
) -> None:
    first = await uploaded(media_api, signed_in_admin)
    assert await uploaded(media_api, signed_in_admin, name="other.jpg") == first
    both = await asyncio.gather(
        *(uploaded(media_api, signed_in_admin, data=picture(color=BLUE)) for _ in range(3))
    )
    assert len({media["id"] for media in both}) == 1
    async with media_api.db.engine.connect() as conn:
        assert await conn.scalar(text("SELECT count(*) FROM media")) == 2


async def test_uploads_are_limited_per_hour(
    media_api: Api, signed_in_admin: EnrolledAdmin, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr("app.modules.media.service.UPLOADS", replace(UPLOADS, limit=2))
    for _ in range(2):
        await uploaded(media_api, signed_in_admin)
    refused = await upload(media_api, signed_in_admin)
    assert (refused.status_code, refused.json()["code"]) == (429, "rate_limited")
    assert int(refused.headers["retry-after"]) > 3000


async def test_a_file_that_cannot_be_stored_leaves_no_record(
    media_api: Api, signed_in_admin: EnrolledAdmin, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def fails(*_: Any) -> None:
        raise ConnectionError

    monkeypatch.setattr(media_api.services.storage, "put", fails)
    with expecting_a_failure(media_api.client):
        assert (await upload(media_api, signed_in_admin)).status_code == 500
    monkeypatch.undo()
    await uploaded(media_api, signed_in_admin)


async def test_a_lost_connection_while_saving_never_costs_the_file(
    media_api: Api, signed_in_admin: EnrolledAdmin, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The database may have saved the record although we never heard so."""
    commit = AsyncSession.commit

    async def commit_then_fail(session: AsyncSession) -> None:
        saved = any(isinstance(item, Media) for item in session.identity_map.values())
        await commit(session)
        if saved:
            raise ConnectionError

    monkeypatch.setattr(AsyncSession, "commit", commit_then_fail)
    with expecting_a_failure(media_api.client):
        assert (await upload(media_api, signed_in_admin)).status_code == 500
    monkeypatch.undo()
    item = await uploaded(media_api, signed_in_admin)
    async with httpx.AsyncClient() as client:
        assert (await client.get(item["url"])).status_code == 200


async def test_list_search_sort_and_unused(media_api: Api, signed_in_admin: EnrolledAdmin) -> None:
    async def names(**params: Any) -> list[str]:
        found = await media_api.client.get(URL, params=params, headers=signed_in_admin.auth)
        assert found.status_code == 200, found.text
        return [item["filename"] for item in found.json()["items"]]

    red = await uploaded(media_api, signed_in_admin, name="b.jpg", defaultAlt="Machhapuchhre 100%")
    media_api.clock.advance(minutes=1)
    await uploaded(media_api, signed_in_admin, data=picture(color=BLUE), name="a.jpg")
    await use(media_api, red["id"])
    assert await names() == ["a.jpg", "b.jpg"]
    assert await names(sort="-createdAt", pageSize=1, page=2) == ["b.jpg"]
    # The table's headers sort both ways.
    assert await names(sort="createdAt") == await names(sort="-filename") == ["b.jpg", "a.jpg"]
    assert await names(sort="filename") == ["a.jpg", "b.jpg"]
    assert await names(q="machha 100%") == ["b.jpg"]
    assert await names(q="%") == ["b.jpg"]
    assert await names(unused="true") == ["a.jpg"]
    assert await names(unused="false") == ["a.jpg", "b.jpg"]


async def test_update_needs_the_current_version(
    media_api: Api, signed_in_admin: EnrolledAdmin
) -> None:
    media = await uploaded(media_api, signed_in_admin, defaultAlt="Old")
    url, auth = f"{URL}/{media['id']}", signed_in_admin.auth
    credit = {"author": "Maya", "license": "CC BY 4.0", "sourceUrl": "https://example.com/x"}
    changed = await media_api.client.patch(
        url, json={"version": 1, "defaultAlt": "New", "credit": credit}, headers=auth
    )
    assert changed.status_code == 200, changed.text
    after = changed.json()
    assert (after["version"], after["defaultAlt"], after["credit"]) == (2, "New", credit)
    stale = await media_api.client.patch(url, json={"version": 1, "defaultAlt": "x"}, headers=auth)
    assert (stale.status_code, stale.json()["code"]) == (409, "version_conflict")
    assert stale.json()["current"] == after
    kept = await media_api.client.patch(url, json={"version": 2, "credit": None}, headers=auth)
    assert (kept.json()["defaultAlt"], kept.json()["credit"]) == ("New", None)
    for bad in (
        {"defaultAlt": "x"},
        {"version": 3, "url": "https://example.com"},
        {"version": 3, "defaultAlt": None},
        {"version": 3, "credit": credit | {"sourceUrl": "http://example.com"}},
        {"version": 3, "credit": credit | {"licenseUrl": "javascript:alert(1)"}},
    ):
        response = await media_api.client.patch(url, json=bad, headers=auth)
        assert response.status_code == 422, bad


async def test_a_used_image_shows_where_and_cannot_be_deleted(
    media_api: Api, signed_in_admin: EnrolledAdmin
) -> None:
    await media_api.confirm_password()
    media = await uploaded(media_api, signed_in_admin)
    entity_id = await use(media_api, media["id"], title="Langtang Valley")
    url = f"{URL}/{media['id']}"
    refused = await media_api.client.delete(url, headers=signed_in_admin.auth)
    assert (refused.status_code, refused.json()["code"]) == (409, "in_use")
    used_by = [{"type": "destination", "id": entity_id, "title": "Langtang Valley"}]
    assert refused.json()["current"]["usedBy"] == used_by
    async with media_api.db.sessionmaker() as session:  # the destination takes it off again
        uses = MediaUses(session, media_api.services.storage)
        await uses.set("destination", entity_id, "Langtang Valley", {})
        await session.commit()
    assert (await media_api.client.delete(url, headers=signed_in_admin.auth)).status_code == 204


async def test_delete_removes_the_file_and_the_record(
    media_api: Api, signed_in_admin: EnrolledAdmin
) -> None:
    await media_api.confirm_password()
    media = await uploaded(media_api, signed_in_admin)
    url = f"{URL}/{media['id']}"
    assert (await media_api.client.delete(url, headers=signed_in_admin.auth)).status_code == 204
    assert (await media_api.client.get(url, headers=signed_in_admin.auth)).status_code == 404
    assert (await media_api.client.delete(url, headers=signed_in_admin.auth)).status_code == 404
    await media_api.deliver()
    assert (await public(media["url"])).status_code in {403, 404}
    again = await uploaded(media_api, signed_in_admin)
    assert (await public(again["url"])).status_code == 200


async def test_delete_needs_a_recent_password_check(
    media_api: Api, signed_in_admin: EnrolledAdmin
) -> None:
    media = await uploaded(media_api, signed_in_admin)
    refused = await media_api.client.delete(f"{URL}/{media['id']}", headers=signed_in_admin.auth)
    assert (refused.status_code, refused.json()["code"]) == (403, "reauth_required")


async def test_using_an_unknown_image_is_a_field_error(media_api: Api) -> None:
    with pytest.raises(ValidationFailedError) as caught:
        await use(media_api, str(new_id()))
    assert caught.value.fields is not None
    assert [(f.path, f.code) for f in caught.value.fields] == [("coverImage", "not_found")]


async def test_using_and_deleting_at_once_never_leaves_a_missing_image(
    media_api: Api, signed_in_admin: EnrolledAdmin
) -> None:
    await media_api.confirm_password()
    for n in range(6):
        media = await uploaded(media_api, signed_in_admin, data=picture(color=(n * 20, 90, 90)))
        used, deleted = await asyncio.gather(
            use(media_api, media["id"]),
            media_api.client.delete(f"{URL}/{media['id']}", headers=signed_in_admin.auth),
            return_exceptions=True,
        )
        assert not isinstance(deleted, BaseException)
        if isinstance(used, BaseException):
            assert isinstance(used, ValidationFailedError)
            assert deleted.status_code == 204
        else:
            assert deleted.status_code == 409


async def test_every_change_is_audited(media_api: Api, signed_in_admin: EnrolledAdmin) -> None:
    await media_api.confirm_password()
    media = await uploaded(media_api, signed_in_admin, defaultAlt="Old")
    url, auth = f"{URL}/{media['id']}", signed_in_admin.auth
    await media_api.client.patch(url, json={"version": 1, "defaultAlt": "New"}, headers=auth)
    await media_api.client.delete(url, headers=auth)
    found = await media_api.client.get(
        "/api/v1/admin/audit-logs", params={"entityType": "media"}, headers=auth
    )
    entries = {entry["action"]: entry for entry in found.json()["items"]}
    assert set(entries) == {"media.upload", "media.update", "media.delete"}
    assert {entry["entityId"] for entry in entries.values()} == {media["id"]}
    assert entries["media.update"]["changes"] == [
        {"path": "defaultAlt", "from": "Old", "to": "New"}
    ]


async def test_other_requests_are_answered_during_a_large_upload(
    media_api: Api, signed_in_admin: EnrolledAdmin
) -> None:
    loop = asyncio.get_running_loop()
    working = asyncio.create_task(
        upload(media_api, signed_in_admin, picture("PNG", (8000, 5000), RED), mime="image/png")
    )
    slowest = 0.0
    while not working.done():
        started = loop.time()
        assert (await media_api.client.get("/health/live")).status_code == 200
        slowest = max(slowest, loop.time() - started)
        await asyncio.sleep(0.02)
    assert (await working).status_code == 201
    assert slowest < 0.5


async def test_a_long_json_body_in_chunks_is_413_too(
    media_api: Api, signed_in_admin: EnrolledAdmin
) -> None:
    async def body() -> Any:
        for _ in range(3):
            yield b" " * 600_000

    headers = signed_in_admin.auth | {"Content-Type": "application/json"}
    response = await media_api.client.patch(f"{URL}/{new_id()}", content=body(), headers=headers)
    assert (response.status_code, response.json()["code"]) == (413, "payload_too_large")
