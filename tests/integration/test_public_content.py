"""What visitors can read: published content only, and nothing of the admin's (AC-05, AC-06)."""

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import timedelta
from typing import Any

import httpx
import pytest
from sqlalchemy import event, text

from app.core.dates import nepal_date
from tests.integration.content_data import EVEREST, LANGTANG, make_media, problem
from tests.integration.content_world import DAY, World, days

pytestmark = pytest.mark.usefixtures("site")


async def call(world: World, path: str, **params: Any) -> httpx.Response:
    return await world.api.client.get(f"/api/v1/public/{path}", params=params)


async def read(world: World, path: str, **params: Any) -> Any:
    response = await call(world, path, **params)
    assert response.status_code == 200, response.text
    return response.json()


async def slugs(world: World, path: str, **params: Any) -> list[str]:
    return [item["slug"] for item in (await read(world, path, **params))["items"]]


def day(world: World, offset: int) -> str:
    return (nepal_date(world.api.clock.now()) + timedelta(days=offset)).isoformat()


async def add_date(world: World, package: dict[str, Any], offset: int, **more: Any) -> str:
    body = {"startDate": day(world, offset), "seatsTotal": 8} | more
    made = await world.call("POST", f"packages/{package['id']}/departures", body)
    assert made.status_code == 201, made.text
    found: str = made.json()["id"]
    return found


@pytest.fixture
async def trip(world: World) -> dict[str, dict[str, Any]]:
    """A published package with everything around it, and drafts beside it."""
    image = {"mediaId": await make_media(world.api), "alt": "The trail at dawn"}
    place = await world.add("destinations", publish=True, coverImage=image, gallery=[image])
    route = await world.add("routes", publish=True, destinationId=place["id"], days=days(3))
    place = (await world.change("destinations", place, referenceRouteId=route["id"])).json()
    guide = await world.add(
        "guides",
        publish=True,
        destinationIds=[place["id"], (await world.add("destinations"))["id"]],
        photo=image,
        licenceNumber="NTB-4711",
        contact={"phone": "+9779812345678", "email": "guide@example.com"},
    )
    package = await world.add(
        "packages",
        publish=True,
        destinationId=place["id"],
        routeId=route["id"],
        guideIds=[guide["id"]],
        coverImage=image,
        seo={"title": "Three days"},
    )
    await world.add("packages", destinationId=place["id"], routeId=route["id"])
    return {"destination": place, "route": route, "guide": guide, "package": package}


# ---- the shapes


async def test_a_destination_with_everything(world: World, trip: dict[str, Any]) -> None:
    place, package, guide = trip["destination"], trip["package"], trip["guide"]
    found = await read(world, f"destinations/{place['slug']}")
    for name in ("id", "name", "summary", "typicalDays", "permits", "startPoint", "popularity"):
        assert found[name] == place[name]
    assert found["route"] == trip["route"]["days"]
    assert found["coverImage"]["alt"] == "The trail at dawn"
    assert found["gallery"] == [found["coverImage"]]
    assert found["fromPrice"] == package["pricePerPerson"]
    assert found["region"]["id"] == EVEREST
    assert [item["id"] for item in found["packages"]] == [package["id"]]
    assert [item["id"] for item in found["guides"]] == [guide["id"]]


async def test_a_package_with_everything(world: World, trip: dict[str, Any]) -> None:
    package = trip["package"]
    first = await add_date(world, package, 5)
    await add_date(world, package, 9, status="closed")
    found = await read(world, f"packages/{package['slug']}")
    for name in ("id", "title", "durationDays", "pricePerPerson", "groupSize", "guideIds", "seo"):
        assert found[name] == package[name]
    assert found["itinerary"] == trip["route"]["days"]
    assert found["destination"]["id"] == trip["destination"]["id"]
    assert found["region"]["id"] == EVEREST
    assert [guide["name"] for guide in found["guides"]] == [trip["guide"]["name"]]
    assert found["departures"][0] == {
        "id": first,
        "packageId": package["id"],
        "startDate": day(world, 5),
        "seatsTotal": 8,
        "seatsLeft": 8,
        "status": "open",
    }
    assert [item["status"] for item in found["departures"]] == ["open", "sold_out"]
    (listed,) = (await read(world, "packages"))["items"]
    assert listed["nextDeparture"] == found["departures"][0]


async def test_a_guide_with_everything(world: World, trip: dict[str, Any]) -> None:
    guide, place = trip["guide"], trip["destination"]
    found = await read(world, f"guides/{guide['slug']}")
    assert set(found) == {
        "id",
        "slug",
        "name",
        "photo",
        "bio",
        "languages",
        "yearsExperience",
        "destinationIds",
        "availability",
        "availabilityNote",
        "destinations",
        "packages",
    }
    assert found["destinationIds"] == [place["id"]]  # not the draft
    assert [item["id"] for item in found["destinations"]] == [place["id"]]
    assert [item["id"] for item in found["packages"]] == [trip["package"]["id"]]


# ---- what must not be seen

PRIVATE = {
    "version",
    "createdAt",
    "createdBy",
    "updatedBy",
    "publishedAt",
    "licenceNumber",
    "consent",
    "seatsHeld",
    "seatsBooked",
    "mediaId",
    "scope",
    "packageCount",
    "bookingCount",
}


def names_in(value: Any) -> set[str]:
    if isinstance(value, dict):
        return set(value).union(*(names_in(item) for item in value.values()))
    if isinstance(value, list):
        return set().union(*(names_in(item) for item in value))
    return set()


async def test_no_private_field_in_any_answer(world: World, trip: dict[str, Any]) -> None:
    await add_date(world, trip["package"], 5)
    page = await world.add("pages", publish=True)
    await world.add("faqs", publish=True)
    await world.add("testimonials", publish=True, photo=trip["guide"]["photo"])
    own = {
        "destinations": trip["destination"],
        "packages": trip["package"],
        "guides": trip["guide"],
        "pages": page,
    }
    document = world.api.client._transport.app.openapi()  # type: ignore[attr-defined]
    prefix = "/api/v1/public/"
    paths = [path.removeprefix(prefix) for path in document["paths"] if path.startswith(prefix)]
    assert len(paths) == 13
    for path in paths:
        kind = path.split("/")[0]
        answer = await call(
            world, path.replace("{slug}", own[kind]["slug"]) if "{" in path else path
        )
        assert answer.status_code == 200, path
        assert answer.json(), path
        assert not names_in(answer.json()) & PRIVATE, path
        assert "NTB-4711" not in answer.text
        assert "guide@example.com" not in answer.text


@pytest.mark.parametrize("kind", ["destinations", "packages", "guides", "pages"])
async def test_drafts_and_archived_items_are_404(world: World, kind: str) -> None:
    item = await world.add(kind)
    path = f"{kind}/{item['slug']}"
    assert problem(await call(world, path))[:2] == (404, "not_found")
    item = await world.act(kind, item, "publish")
    assert (await read(world, path))["slug"] == item["slug"]
    entries = (await read(world, "sitemap"))[kind]
    assert {"slug": item["slug"], "updatedAt": item["updatedAt"]} in entries
    if kind != "pages":
        assert item["slug"] in await slugs(world, kind)
    await world.act(kind, item, "archive")
    assert (await call(world, path)).status_code == 404
    assert item["slug"] not in [e["slug"] for e in (await read(world, "sitemap"))[kind]]
    if kind != "pages":
        assert item["slug"] not in await slugs(world, kind)


@pytest.mark.parametrize("part", ["destination", "route"])
async def test_a_package_whose_place_was_taken_back_is_not_shown(
    world: World, trip: dict[str, Any], part: str
) -> None:
    package = trip["package"]
    place = trip["destination"]
    await world.act(f"{part}s", trip[part], "unpublish")
    assert (await call(world, f"packages/{package['slug']}")).status_code == 404
    assert await slugs(world, "packages") == []
    assert (await read(world, "sitemap"))["packages"] == []
    guide = await read(world, f"guides/{trip['guide']['slug']}")
    assert guide["packages"] == []
    if part == "route":
        found = await read(world, f"destinations/{place['slug']}")
        assert (found["route"], found["packages"], found["fromPrice"]) == ([], [], None)
        assert await slugs(world, "destinations", budgetMax=10**8) == []
    else:
        assert (guide["destinations"], guide["destinationIds"]) == ([], [])


async def test_a_guide_taken_back_leaves_the_package(world: World, trip: dict[str, Any]) -> None:
    await world.act("guides", trip["guide"], "unpublish")
    found = await read(world, f"packages/{trip['package']['slug']}")
    assert (found["guides"], found["guideIds"]) == ([], [])
    assert (await read(world, f"destinations/{trip['destination']['slug']}"))["guides"] == []


@pytest.mark.parametrize("kind", ["destinations", "packages", "guides", "pages"])
async def test_an_old_address_finds_the_item(world: World, kind: str) -> None:
    item = await world.add(kind, publish=True)
    await world.change(kind, item, slug="a-new-address")
    assert (await read(world, f"{kind}/{item['slug']}"))["slug"] == "a-new-address"


@pytest.mark.parametrize("kind", ["destinations", "packages", "guides", "pages"])
async def test_a_draft_does_not_take_an_old_address_from_a_live_item(
    world: World, kind: str
) -> None:
    live = await world.add(kind, publish=True)
    old = live["slug"]
    await world.change(kind, live, slug="a-new-address")
    draft = await world.add(kind, slug=old)
    assert (await read(world, f"{kind}/{old}"))["slug"] == "a-new-address"
    draft = (await world.change(kind, draft, slug="given-up")).json()
    assert (await read(world, f"{kind}/{old}"))["slug"] == "a-new-address"
    draft = (await world.change(kind, draft, slug=old)).json()
    await world.act(kind, draft, "publish")  # now the address is its own
    assert (await read(world, f"{kind}/{old}"))["id" if kind != "pages" else "slug"] == (
        draft["id"] if kind != "pages" else old
    )


@pytest.mark.parametrize("kind", ["destinations", "packages", "guides"])
async def test_a_withdrawn_item_does_not_take_one_either(world: World, kind: str) -> None:
    live = await world.add(kind, publish=True)
    old = live["slug"]
    await world.change(kind, live, slug="a-new-address")
    other = await world.act(kind, await world.add(kind, publish=True), "unpublish")
    other = (await world.change(kind, other, slug=old)).json()
    assert (await world.change(kind, other, slug="elsewhere")).status_code == 200
    assert (await read(world, f"{kind}/{old}"))["id"] == live["id"]


@pytest.mark.parametrize("kind", ["destinations", "packages", "guides", "testimonials"])
async def test_a_page_far_past_the_end_is_empty(world: World, kind: str) -> None:
    await world.add(kind, publish=True)
    for page in (2, 10**20):
        found = await read(world, kind, page=page)
        assert (found["items"], found["total"]) == ([], 1)


async def test_an_address_that_cannot_exist_is_404(world: World) -> None:
    for kind in ("destinations", "packages", "guides", "pages"):
        for slug in ("nothing-here", "Upper", "%00", "x" * 300, "a%20b"):
            assert (await call(world, f"{kind}/{slug}")).status_code == 404, (kind, slug)


# ---- departures


async def test_which_dates_are_shown(world: World, trip: dict[str, Any]) -> None:
    package = trip["package"]
    old, past, full, held, gone = [await add_date(world, package, n) for n in (1, 2, 3, 4, 5)]
    await add_date(world, package, 6)
    async with world.api.db.engine.begin() as conn:
        for what, item in (
            (f"start_date = '{day(world, -31)}'", old),
            (f"start_date = '{day(world, -30)}'", past),
            ("seats_booked = 8", full),
            ("seats_booked = 5, seats_held = 3", held),
            ("status = 'cancelled'", gone),
        ):
            await conn.execute(
                text(f"UPDATE departures SET {what} WHERE id = :id"),  # noqa: S608
                {"id": item},
            )
    found = (await read(world, f"packages/{package['slug']}"))["departures"]
    # The page shows recent ones as "Departed"; the date says so, not the status.
    assert found[0]["startDate"] == day(world, -30)
    assert [(item["status"], item["seatsLeft"]) for item in found] == [
        ("open", 8),
        ("sold_out", 0),
        ("sold_out", 0),
        ("cancelled", 8),
        ("open", 8),
    ]
    (listed,) = (await read(world, "packages"))["items"]
    assert listed["nextDeparture"]["startDate"] == day(world, 6)


# ---- lists


async def priced(world: World, place: dict[str, Any], *prices: tuple[int, str]) -> None:
    route = await world.add("routes", publish=True, destinationId=place["id"])
    for amount, currency in prices:
        await world.add(
            "packages",
            publish=True,
            destinationId=place["id"],
            routeId=route["id"],
            pricePerPerson={"amount": amount, "currency": currency},
        )


async def test_filters_and_sorts_of_destinations(world: World) -> None:
    def fields(low: int, high: int, **more: Any) -> dict[str, Any]:
        return {"typicalDays": {"min": low, "max": high}} | more

    ama = await world.add(
        "destinations",
        publish=True,
        **fields(10, 14, slug="ama", name="Ama Dablam", popularity=5),
    )
    bhim = await world.add(
        "destinations",
        publish=True,
        **fields(3, 5, slug="bhim", name="bhimtang", popularity=9, regionId=LANGTANG),
    )
    chola = await world.add(
        "destinations",
        publish=True,
        **fields(6, 9, slug="chola", name="Chòla", difficulty="strenuous", endPoint="Gokyo"),
    )
    await priced(world, ama, (90_000, "USD"), (80_000, "USD"), (5, "NPR"))
    await priced(world, bhim, (70_000, "USD"), (9_000_000, "NPR"))  # a tie: rupees win
    route = await world.add(
        "routes", publish=True, destinationId=chola["id"], days=[DAY | {"to": "Dzongla"}]
    )
    await world.change("destinations", chola, referenceRouteId=route["id"])

    for params, expected in (
        ({}, ["bhim", "ama", "chola"]),
        ({"sort": "name"}, ["ama", "bhim", "chola"]),
        ({"sort": "price-asc"}, ["bhim", "ama", "chola"]),
        ({"sort": "price-desc"}, ["bhim", "ama", "chola"]),
        ({"sort": "days-asc"}, ["bhim", "chola", "ama"]),
        ({"sort": "days-desc"}, ["ama", "chola", "bhim"]),
        ({"region": "langtang"}, ["bhim"]),
        ({"region": "nowhere"}, []),
        ({"difficulty": "strenuous"}, ["chola"]),
        ({"minDays": 9, "sort": "name"}, ["ama", "chola"]),
        ({"maxDays": 6, "sort": "name"}, ["bhim", "chola"]),
        ({"budgetMax": 80_000}, ["bhim", "ama"]),
        ({"budgetMax": 75_000, "currency": "USD"}, ["bhim"]),
        ({"budgetMax": 100, "currency": "NPR"}, ["ama"]),
        ({"budgetMax": 10**30, "currency": "NPR"}, ["bhim", "ama"]),
        ({"q": "chola"}, ["chola"]),
        ({"q": "CHÒLA gokyo"}, ["chola"]),
        ({"q": "dzongla"}, ["chola"]),
        ({"q": "langtang"}, ["bhim"]),
        ({"q": "langtang lukla"}, ["bhim"]),
        ({"q": "%"}, []),
        ({"pageSize": 1, "page": 2}, ["ama"]),
    ):
        assert await slugs(world, "destinations", **params) == expected, params
    prices = [item["fromPrice"] for item in (await read(world, "destinations"))["items"]]
    assert prices == [
        {"amount": 9_000_000, "currency": "NPR"},
        {"amount": 80_000, "currency": "USD"},
        None,
    ]
    shown_to_admin = await world.get("destinations", bhim["id"])
    assert shown_to_admin["fromPrice"] == prices[0]
    for bad in ({"sort": "slug"}, {"minDays": 0}, {"budgetMax": 0}, {"status": "draft"}):
        assert (await call(world, "destinations", **bad)).status_code == 422, bad


async def test_filters_and_sorts_of_packages(world: World) -> None:
    far = await world.add("destinations", publish=True, slug="far", name="Fár Valley")
    near = await world.add("destinations", publish=True, slug="near", regionId=LANGTANG)
    route = await world.add("routes", publish=True, destinationId=far["id"])
    there = {"destinationId": far["id"], "routeId": route["id"], "publish": True}
    usd = {"currency": "USD"}
    one = await world.add(
        "packages",
        slug="one",
        title="Zebra walk",
        durationDays=4,
        pricePerPerson=usd | {"amount": 5},
        **there,
    )
    await world.add(
        "packages",
        slug="two",
        title="alpine walk",
        durationDays=9,
        pricePerPerson=usd | {"amount": 9},
        **there,
    )
    three = await world.add(
        "packages",
        publish=True,
        slug="three",
        title="Middle walk",
        destinationId=near["id"],
        durationDays=6,
        pricePerPerson={"amount": 900, "currency": "NPR"},
    )
    await add_date(world, one, 9)
    await add_date(world, three, 4)
    for params, expected in (
        ({}, ["three", "one", "two"]),
        ({"sort": "next-departure"}, ["three", "one", "two"]),
        ({"sort": "departure"}, ["three", "one", "two"]),  # what the frontend sends
        ({"sort": "price-asc"}, ["three", "one", "two"]),
        ({"sort": "price-desc"}, ["three", "two", "one"]),
        ({"sort": "days-asc"}, ["one", "three", "two"]),
        ({"sort": "title"}, ["two", "three", "one"]),
        ({"destination": "far", "sort": "title"}, ["two", "one"]),
        ({"destination": "nowhere"}, []),
        ({"region": "langtang"}, ["three"]),
        ({"q": "far zebra"}, ["one"]),
    ):
        assert await slugs(world, "packages", **params) == expected, params


async def test_filters_and_sorts_of_guides(world: World) -> None:
    place = await world.add("destinations", publish=True, slug="far")
    await world.add("guides", publish=True, slug="ang", name="ang", yearsExperience=2)
    await world.add(
        "guides",
        publish=True,
        slug="bir",
        name="Bir",
        languages=["fr"],
        destinationIds=[place["id"]],
        bio="Knows every flower.",
    )
    for params, expected in (
        ({}, ["ang", "bir"]),
        ({"sort": "-yearsExperience"}, ["bir", "ang"]),
        ({"language": "fr"}, ["bir"]),
        ({"destination": "far"}, ["bir"]),
        ({"q": "flower"}, ["bir"]),
    ):
        assert await slugs(world, "guides", **params) == expected, params


async def test_faqs_of_a_place(world: World, trip: dict[str, Any]) -> None:
    place, package = trip["destination"], trip["package"]
    scopes: dict[str, dict[str, Any]] = {
        "general": {"type": "general"},
        "destination": {"type": "destination", "destinationId": place["id"]},
        "package": {"type": "package", "packageId": package["id"]},
    }
    made = {}
    for name, scope in scopes.items():
        last = await world.add("faqs", publish=True, scope=scope, position=5)
        first = await world.add("faqs", publish=True, scope=scope, position=1)
        await world.add("faqs", scope=scope)
        made[name] = [first["id"], last["id"]]

    async def ids(**params: Any) -> list[str]:
        return [item["id"] for item in await read(world, "faqs", **params)]

    assert await ids() == made["general"]
    assert await ids(scope="destination", slug=place["slug"]) == made["destination"]
    assert await ids(scope="package", slug=package["slug"]) == made["package"]
    assert await ids(scope="package", slug=place["slug"]) == []
    assert await ids(scope="package") == []
    (faq, _) = await read(world, "faqs")
    assert set(faq) == {"id", "question", "answer", "category"}
    await world.act("destinations", place, "unpublish")
    assert await ids(scope="destination", slug=place["slug"]) == []


async def test_testimonials(world: World) -> None:
    place = await world.add("destinations", publish=True)
    about = {"destinationId": place["id"], "publish": True}
    old = await world.add("testimonials", tripMonth="2025-03", **about)
    new = await world.add("testimonials", publish=True, tripMonth="2026-10")
    await world.add("testimonials")
    found = (await read(world, "testimonials"))["items"]
    assert [item["id"] for item in found] == [new["id"], old["id"]]
    assert [item["destinationSlug"] for item in found] == [None, place["slug"]]
    (only,) = (await read(world, "testimonials", destination=place["slug"]))["items"]
    assert only["id"] == old["id"]
    await world.act("destinations", place, "unpublish")
    found = (await read(world, "testimonials"))["items"]
    assert [item["destinationSlug"] for item in found] == [None, None]
    assert (await read(world, "testimonials", destination=place["slug"]))["items"] == []


# ---- speed


@contextmanager
def counted(world: World) -> Iterator[list[str]]:
    seen: list[str] = []

    def note(*args: Any) -> None:
        seen.append(args[2])

    app = world.api.client._transport.app  # type: ignore[attr-defined]
    engine = app.state.db.engine.sync_engine  # the one that answers requests
    event.listen(engine, "before_cursor_execute", note)
    try:
        yield seen
    finally:
        event.remove(engine, "before_cursor_execute", note)


async def test_a_longer_list_needs_no_more_queries(world: World, trip: dict[str, Any]) -> None:
    async def queries() -> dict[str, int]:
        used = {}
        details = [f"{kind}s/{trip[kind]['slug']}" for kind in ("destination", "package", "guide")]
        for path in ("destinations", "packages", "guides", "testimonials", "sitemap", *details):
            with counted(world) as seen:
                await read(world, path)
            used[path] = len(seen)
        return used

    await world.add("testimonials", publish=True, destinationId=trip["destination"]["id"])
    await add_date(world, trip["package"], 3)
    before = await queries()
    for _ in range(3):
        place, route = trip["destination"]["id"], trip["route"]["id"]
        guide = await world.add("guides", publish=True, destinationIds=[place])
        guides = [guide["id"], trip["guide"]["id"]]
        await world.add(
            "packages", publish=True, destinationId=place, routeId=route, guideIds=guides
        )
        package = await world.add("packages", publish=True, guideIds=guides)
        await add_date(world, package, 3)
        await world.add("testimonials", publish=True, destinationId=package["destinationId"])
    assert await queries() == before
    assert min(before.values()) > 0
    assert max(before.values()) <= 16
