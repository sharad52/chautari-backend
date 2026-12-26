"""The rules every content type shares, checked for each type (CI-01, CI-03, CI-07, CI-09)."""

import asyncio
from typing import Any

import pytest
from sqlalchemy import select

from app.core.ids import new_id
from app.modules.content.models import OldSlug
from tests.integration.content_data import audit_entries, make_media, media_uses, problem
from tests.integration.content_world import World

# path under /admin: (name in the audit log, the field it is called by, sorts of the contract
# and of the frontend's tables)
KINDS: dict[str, tuple[str, str, list[str]]] = {
    "destinations": ("destination", "name", ["name", "updatedAt", "popularity"]),
    "routes": ("route", "name", ["name", "updatedAt"]),
    "guides": ("guide", "name", ["name", "updatedAt", "experience"]),
    "packages": ("package", "title", ["title", "updatedAt", "duration", "price"]),
    "pages": ("page", "title", ["title", "updatedAt"]),
    "faqs": ("faq", "question", ["position", "updatedAt"]),
    "testimonials": ("testimonial", "authorName", ["tripMonth", "updatedAt"]),
}
WITH_SLUG = ["destinations", "routes", "guides", "packages", "pages"]
WITH_SEO = ["destinations", "packages", "pages"]
UNKNOWN = str(new_id())

pytestmark = pytest.mark.usefixtures("site")
each_kind = pytest.mark.parametrize("kind", KINDS)


@each_kind
async def test_a_new_item_is_a_draft(world: World, kind: str) -> None:
    body = await world.body(kind)
    made = await world.call("POST", kind, body)
    assert made.status_code == 201, made.text
    item = made.json()
    assert {name: item[name] for name in body} == body
    assert (item["status"], item["version"], item["publishedAt"]) == ("draft", 1, None)
    assert item["createdBy"] == item["updatedBy"] == world.admin.id
    assert (await world.call("GET", f"{kind}/{item['id']}")).json() == item


@each_kind
async def test_what_only_the_server_decides_is_refused(world: World, kind: str) -> None:
    body = await world.body(kind)
    for name in ("status", "id", "version", "publishedAt", "createdBy", "nonsense"):
        response = await world.call("POST", kind, body | {name: "published"})
        assert problem(response) == (422, "validation", [name])
    item = await world.add(kind)
    refused = await world.change(kind, item, status="published")
    assert problem(refused) == (422, "validation", ["status"])


@each_kind
async def test_html_is_refused(world: World, kind: str) -> None:
    _, title, _ = KINDS[kind]
    response = await world.call("POST", kind, await world.body(kind, **{title: "<b>Big</b> one"}))
    assert problem(response) == (422, "validation", [title])


@pytest.mark.parametrize("kind", WITH_SLUG)
async def test_an_address_is_used_once(world: World, kind: str) -> None:
    first, second = await world.add(kind), await world.add(kind)
    taken = (409, "slug_taken", ["slug"])
    body = await world.body(kind, slug=first["slug"])
    assert problem(await world.call("POST", kind, body)) == taken
    assert problem(await world.change(kind, second, slug=first["slug"])) == taken
    assert (await world.change(kind, first)).status_code == 200  # its own address
    for bad in ("Upper-Case", "a", "two--dashes", "-start", "with space", "x" * 81):
        response = await world.call("POST", kind, await world.body(kind, slug=bad))
        assert problem(response) == (422, "validation", ["slug"]), bad


@pytest.mark.parametrize("kind", WITH_SLUG)
async def test_the_same_address_at_the_same_moment(world: World, kind: str) -> None:
    bodies = [await world.body(kind, slug="the-same") for _ in range(2)]
    made = await asyncio.gather(*(world.call("POST", kind, body) for body in bodies))
    assert sorted(r.status_code for r in made) == [201, 409]


async def old_slugs(world: World) -> dict[str, str]:
    async with world.api.db.sessionmaker() as session:
        return {old.slug: str(old.entity_id) for old in await session.scalars(select(OldSlug))}


@pytest.mark.parametrize("kind", WITH_SLUG)
async def test_the_old_address_of_a_published_item_is_kept(world: World, kind: str) -> None:
    draft = await world.add(kind)
    await world.change(kind, draft, slug="never-seen")
    assert await old_slugs(world) == {}

    item = await world.add(kind, publish=True)
    first = item["slug"]
    item = (await world.change(kind, item, slug="second")).json()
    item = (await world.change(kind, item, slug="third")).json()
    assert await old_slugs(world) == {first: item["id"], "second": item["id"]}
    item = (await world.change(kind, item, slug="second")).json()  # back again
    assert await old_slugs(world) == {first: item["id"], "third": item["id"]}
    other = await world.add(kind, slug=first)  # a draft: visitors do not find it there
    assert await old_slugs(world) == {first: item["id"], "third": item["id"]}
    await world.act(kind, other, "publish")  # now the address is its own
    assert await old_slugs(world) == {"third": item["id"]}


@each_kind
async def test_a_stale_version_changes_nothing(world: World, kind: str) -> None:
    _, title, _ = KINDS[kind]
    item = await world.add(kind)
    results = await asyncio.gather(
        *(world.change(kind, item, **{title: text}) for text in ("One name", "Two names"))
    )
    assert sorted(r.status_code for r in results) == [200, 409]
    (winner,) = [r.json() for r in results if r.status_code == 200]
    (loser,) = [r.json() for r in results if r.status_code == 409]
    assert (winner["version"], winner["createdAt"]) == (2, item["createdAt"])
    assert (loser["code"], loser["current"]) == ("version_conflict", winner)
    late = await world.move(kind, item, "publish")
    assert (late.status_code, late.json()["current"]) == (409, winner)


@each_kind
async def test_an_update_without_a_version_is_refused(world: World, kind: str) -> None:
    item = await world.add(kind)
    path = f"{kind}/{item['id']}"
    body = await world.body(kind)
    assert problem(await world.call("PATCH", path, body))[2] == ["version"]
    assert problem(await world.call("POST", f"{path}/publish", {}))[2] == ["version"]


@each_kind
async def test_the_moves_between_statuses(world: World, kind: str) -> None:
    item = await world.add(kind)
    assert problem(await world.move(kind, item, "unpublish"))[:2] == (409, "invalid_state")
    item = await world.act(kind, item, "publish")
    first = item["publishedAt"]
    assert (item["status"], item["version"]) == ("published", 2)
    assert first is not None
    assert problem(await world.move(kind, item, "publish"))[:2] == (409, "invalid_state")
    item = await world.act(kind, item, "unpublish")
    assert (item["status"], item["publishedAt"]) == ("draft", first)
    item = await world.act(kind, item, "archive")
    assert item["status"] == "archived"
    assert problem(await world.move(kind, item, "archive"))[:2] == (409, "invalid_state")
    item = await world.act(kind, item, "publish")
    assert (item["status"], item["updatedBy"]) == ("published", world.admin.id)
    unknown = await world.call("POST", f"{kind}/{item['id']}/destroy", {"version": 1})
    assert unknown.status_code in {404, 405, 422}


@each_kind
async def test_only_an_unseen_item_can_be_deleted(world: World, kind: str) -> None:
    item = await world.add(kind)
    path = f"{kind}/{item['id']}"
    refused = await world.call("DELETE", path)
    assert problem(refused)[:2] == (403, "reauth_required")
    await world.api.confirm_password()
    assert (await world.call("DELETE", path)).status_code == 204
    assert (await world.call("GET", path)).status_code == 404
    assert (await world.call("DELETE", path)).status_code == 404

    seen = await world.act(kind, await world.add(kind, publish=True), "unpublish")
    kept = await world.call("DELETE", f"{kind}/{seen['id']}")
    assert problem(kept)[:2] == (409, "in_use")


@each_kind
async def test_unknown_ids(world: World, kind: str) -> None:
    body = await world.body(kind)
    for method, path, json in (
        ("GET", UNKNOWN, None),
        ("PATCH", UNKNOWN, body | {"version": 1}),
        ("POST", f"{UNKNOWN}/publish", {"version": 1}),
    ):
        response = await world.call(method, f"{kind}/{path}", json)
        assert problem(response)[:2] == (404, "not_found"), (method, path)
    assert (await world.call("GET", f"{kind}/not-an-id")).status_code == 422


@each_kind
async def test_lists(world: World, kind: str) -> None:
    _, title, sorts = KINDS[kind]
    items = []
    for text in ("Beta trail", "alpha trail", "Gamma 100% walk"):
        named: dict[str, Any] = {title: text}
        items.append(await world.add(kind, **named))
        world.api.clock.advance(seconds=1)
    items[1] = await world.act(kind, items[1], "publish")

    async def found(**params: Any) -> list[str]:
        response = await world.call("GET", kind, **params)
        assert response.status_code == 200, response.text
        return [item[title] for item in response.json()["items"] if item["id"] in ids]

    ids = {item["id"] for item in items}
    assert await found(q="trail ALPHA") == ["alpha trail"]
    assert await found(q="0% w") == ["Gamma 100% walk"]
    assert await found(q="100_") == []
    assert await found(status="published") == ["alpha trail"]
    default = {"sort": "-updatedAt"} if kind == "faqs" else {}  # those are in their own order
    assert await found(**default) == ["alpha trail", "Gamma 100% walk", "Beta trail"]
    for sort in sorts:
        up, down = await found(sort=sort), await found(sort=f"-{sort}")
        assert sorted(up) == sorted(down) == sorted(item[title] for item in items)
        if sort == title:
            assert up == down[::-1] == ["alpha trail", "Beta trail", "Gamma 100% walk"]
        if sort == "updatedAt":
            assert up == down[::-1] == ["Beta trail", "Gamma 100% walk", "alpha trail"]
    page = (await world.call("GET", kind, pageSize=2, page=2)).json()
    assert (page["page"], page["pageSize"]) == (2, 2)
    assert page["totalPages"] == -(-page["total"] // 2)
    for bad in ({"sort": "slug; drop table"}, {"status": "gone"}, {"pageSize": 101}, {"x": 1}):
        assert (await world.call("GET", kind, **bad)).status_code == 422, bad


@each_kind
async def test_every_change_is_audited_once(world: World, kind: str) -> None:
    entity, title, _ = KINDS[kind]
    item = await world.add(kind)
    old = item[title]
    item = (await world.change(kind, item, **{title: "Another name"})).json()
    for action in ("publish", "unpublish", "archive"):
        item = await world.act(kind, item, action)
    entries = [
        entry
        for entry in await audit_entries(world.api, world.admin, entity)
        if entry["entityId"] == item["id"]
    ]
    done = ("create", "update", "publish", "unpublish", "archive")
    assert [entry["action"] for entry in entries] == [f"{entity}.{name}" for name in done]
    assert entries[1]["changes"] == [{"path": title, "from": old, "to": "Another name"}]


@pytest.mark.parametrize("kind", WITH_SEO)
async def test_the_search_texts_and_the_share_image(world: World, kind: str) -> None:
    entity, title, _ = KINDS[kind]
    image = await make_media(world.api)
    item = await world.add(kind, seo={"title": "Found", "ogImageId": image})
    assert item["seo"] == {"title": "Found", "ogImageId": image}
    # The form knows nothing of the image and does not send it: it stays.
    item = (await world.change(kind, item, seo={"description": "Shown"})).json()
    assert item["seo"] == {"description": "Shown", "ogImageId": image}
    expected = [{"type": entity, "id": item["id"], "title": item[title]}]
    assert await media_uses(world.api, world.admin, image) == expected
    item = (await world.change(kind, item, seo={"ogImageId": None})).json()
    assert item["seo"] == {}
    assert await media_uses(world.api, world.admin, image) == []
    unknown = await world.change(kind, item, seo={"ogImageId": UNKNOWN})
    assert problem(unknown) == (422, "validation", ["seo.ogImageId"])
