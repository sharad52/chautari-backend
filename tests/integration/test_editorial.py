"""What is particular to pages, FAQs and testimonials."""

import asyncio
from datetime import UTC, datetime
from typing import Any

import httpx
import pytest

from app.core.ids import new_id
from app.modules.editorial import models, service
from tests.helpers import FakeClock
from tests.integration.content_data import audit_entries, make_media, media_uses, problem, sections
from tests.integration.content_world import World

pytestmark = pytest.mark.usefixtures("site")
UNKNOWN = str(new_id())


async def refused(world: World, kind: str, cases: list[tuple[dict[str, Any], str]]) -> None:
    for changes, path in cases:
        response = await world.call("POST", kind, await world.body(kind, **changes))
        assert problem(response) == (422, "validation", [path]), changes


async def test_page_fields(world: World) -> None:
    await refused(
        world,
        "pages",
        [
            ({"slug": "login"}, "slug"),
            ({"slug": "when-to-go"}, "slug"),
            ({"title": "x"}, "title"),
            ({"summary": "x" * 301}, "summary"),
            ({"body": ""}, "body"),
            ({"body": "<script>x</script>"}, "body"),
            ({"body": "x" * 20_001}, "body"),
        ],
    )
    page = await world.add("pages")
    assert problem(await world.change("pages", page, slug="admin"))[2] == ["slug"]


# ---- FAQs


async def test_faq_fields(world: World) -> None:
    await refused(
        world,
        "faqs",
        [
            ({"question": "Why?"}, "question"),
            ({"answer": "Yes."}, "answer"),
            ({"category": "weather"}, "category"),
            ({"position": 1000}, "position"),
            ({"scope": {"type": "destination", "destinationId": UNKNOWN}}, "scope"),
            ({"scope": {"type": "package", "packageId": UNKNOWN}}, "scope"),
        ],
    )
    for scope in (
        {"type": "planet"},
        {"type": "destination"},
        {"type": "general", "packageId": UNKNOWN},
        "general",
    ):
        response = await world.call("POST", "faqs", await world.body("faqs", scope=scope))
        assert problem(response)[:2] == (422, "validation"), scope


async def test_the_place_of_a_faq(world: World) -> None:
    package = await world.add("packages")
    place = {"type": "destination", "destinationId": package["destinationId"]}
    faq = await world.add("faqs", scope=place)
    assert faq["scope"] == place
    trip = {"type": "package", "packageId": package["id"]}
    faq = (await world.change("faqs", faq, scope=trip)).json()
    assert faq["scope"] == trip
    general = await world.add("faqs", category="safety")
    for params, expected in (
        ({"scope": "package"}, faq),
        ({"scope": "general"}, general),
        ({"category": "safety"}, general),
    ):
        found = (await world.call("GET", "faqs", **params)).json()["items"]
        assert [item["id"] for item in found] == [expected["id"]], params
    await world.api.confirm_password()
    kept = await world.call("DELETE", f"packages/{package['id']}")
    assert problem(kept)[:2] == (409, "in_use")


async def order(world: World, faqs: list[dict[str, Any]]) -> httpx.Response:
    items = [{"id": faq["id"], "version": faq["version"]} for faq in faqs]
    return await world.call("PUT", "faqs/order", {"items": items})


async def listed(world: World, **params: Any) -> list[str]:
    found = (await world.call("GET", "faqs", **params)).json()["items"]
    return [item["id"] for item in found]


async def test_the_order_of_faqs(world: World) -> None:
    faqs = []
    for _ in range(3):
        faqs.append(await world.add("faqs", position=999))  # as the form saves a new one
        world.api.clock.advance(seconds=1)
    ids = [faq["id"] for faq in faqs]
    assert await listed(world) == ids  # those never ordered: oldest first
    turned = faqs[::-1]
    assert (await order(world, turned)).status_code == 204
    assert await listed(world) == await listed(world, sort="position") == ids[::-1]
    assert await listed(world, sort="-position") == ids
    now = [await world.get("faqs", faq["id"]) for faq in turned]
    assert [(faq["position"], faq["version"]) for faq in now] == [(0, 2), (1, 2), (2, 2)]
    entry = (await audit_entries(world.api, world.admin, "faq"))[-1]
    assert (entry["action"], entry["entityId"]) == ("faq.reorder", None)
    (change,) = entry["changes"]
    assert (change["path"], ids[0] in str(change["from"])) == ("order", True)


async def test_two_orders_at_the_same_moment(world: World) -> None:
    faqs = [await world.add("faqs") for _ in range(4)]
    done = await asyncio.gather(order(world, faqs), order(world, faqs[::-1]))
    assert sorted(r.status_code for r in done) == [204, 409]


async def test_one_stale_faq_refuses_the_whole_order(world: World) -> None:
    faqs = [await world.add("faqs", position=n) for n in range(3)]
    changed = (await world.change("faqs", faqs[1], question="Another question?")).json()
    stale = await order(world, faqs[::-1])
    assert problem(stale)[:2] == (409, "version_conflict")
    assert stale.json()["current"] == changed
    assert await listed(world) == [faq["id"] for faq in faqs]
    assert (await world.get("faqs", faqs[0]["id"]))["version"] == 1
    gone = await order(world, [faqs[0], {"id": UNKNOWN, "version": 1}])
    assert problem(gone)[:2] == (404, "not_found")
    assert problem(await order(world, [faqs[0], faqs[0]])) == (422, "validation", ["items"])
    assert problem(await order(world, [])) == (422, "validation", ["items"])


# ---- testimonials


async def test_testimonial_fields(world: World) -> None:
    """Today is 1 March 2027."""
    given = {"givenAt": "2027-03-01", "method": "form"}
    await refused(
        world,
        "testimonials",
        [
            ({"authorName": "A"}, "authorName"),
            ({"authorCountry": "de"}, "authorCountry"),
            ({"quote": "Too short"}, "quote"),
            ({"rating": 6}, "rating"),
            ({"rating": 4.5}, "rating"),
            ({"tripMonth": "2026-13"}, "tripMonth"),
            ({"tripMonth": "2027-04"}, "tripMonth"),
            ({"consent": given | {"givenAt": "2027-03-02"}}, "consent.givenAt"),
            ({"consent": given | {"method": "phone"}}, "consent.method"),
            ({"destinationId": UNKNOWN}, "destinationId"),
            ({"packageId": UNKNOWN}, "packageId"),
            ({"photo": {"mediaId": UNKNOWN, "alt": "Anna smiling"}}, "photo.mediaId"),
        ],
    )
    await world.add("testimonials", tripMonth="2027-03", consent=given)


async def test_a_testimonial_with_everything(world: World) -> None:
    package = await world.add("packages")
    photo = {"mediaId": await make_media(world.api), "alt": "Anna smiling"}
    fields = {
        "destinationId": package["destinationId"],
        "packageId": package["id"],
        "photo": photo,
        "rating": 5,
    }
    item = await world.add("testimonials", **fields)
    assert {name: item[name] for name in fields} == fields
    await world.add("testimonials")
    (use,) = await media_uses(world.api, world.admin, photo["mediaId"])
    assert (use["type"], use["title"]) == ("testimonial", item["authorName"])
    found = await world.call("GET", "testimonials", destinationId=package["destinationId"])
    assert [found_item["id"] for found_item in found.json()["items"]] == [item["id"]]


async def test_no_testimonial_without_consent(world: World) -> None:
    item = await world.add("testimonials", consent=None)
    refusal = await world.move("testimonials", item, "publish")
    assert problem(refusal) == (422, "unpublished_dependency", ["consent"])
    consent = {"givenAt": "2026-11-20", "method": "written"}
    item = (await world.change("testimonials", item, consent=consent)).json()
    item = await world.act("testimonials", item, "publish")
    taken_off = await world.change("testimonials", item, consent=None)
    assert problem(taken_off) == (422, "validation", ["consent"])
    assert taken_off.json()["fields"][0]["code"] == "required"
    item = await world.act("testimonials", item, "unpublish")
    assert (await world.change("testimonials", item, consent=None)).status_code == 200


async def test_an_edit_that_leaves_consent_out_keeps_it(world: World) -> None:
    item = await world.add("testimonials", publish=True)
    names = ("authorName", "authorCountry", "quote", "tripMonth", "version")
    body = {name: item[name] for name in names} | {"rating": 4}
    changed = await world.call("PATCH", f"testimonials/{item['id']}", body)
    assert (changed.status_code, changed.json()["consent"]) == (200, item["consent"])


async def test_today_is_the_day_in_nepal(world: World) -> None:
    """At 20:00 UTC on the last day of March it is already April in Nepal."""
    evening = FakeClock(datetime(2027, 3, 31, 20, 0, tzinfo=UTC))
    async with world.api.db.sessionmaker() as session:
        testimonials = service.TestimonialService(session, world.api.services)
        testimonials.clock = evening
        for month, wrong in (("2027-04", []), ("2027-05", ["tripMonth"])):
            item = models.Testimonial(status="draft")
            problems = await testimonials.check(item, {"trip_month": month})
            assert [problem.path for problem in problems] == wrong


# ---- the homepage


async def test_a_section_whose_picks_are_all_hidden_is_left_out(world: World) -> None:
    """An empty list would tell the site to show items the owner did not pick."""
    draft = (await world.add("destinations"))["id"]
    section = "popularDestinations"
    data = {section["type"]: section["data"] for section in sections(UNKNOWN)}[section]
    url = f"homepage/sections/{section}"

    async def shown() -> list[str]:
        page = (await world.api.client.get("/api/v1/public/homepage")).json()
        return [item["type"] for item in page]

    assert section in await shown()  # nothing picked: the usual ones
    body = {"version": 1, "data": data | {"destinationIds": [draft]}}
    assert (await world.call("PATCH", url, body)).status_code == 200
    assert section not in await shown()


async def test_the_homepage_shows_published_picks_only(world: World) -> None:
    keys = {
        "popularDestinations": ("destinations", "destinationIds"),
        "testimonials": ("testimonials", "testimonialIds"),
        "faq": ("faqs", "faqIds"),
    }
    data = {section["type"]: section["data"] for section in sections(UNKNOWN)}
    expected = {}
    for section, (kind, key) in keys.items():
        shown = [(await world.add(kind, publish=True))["id"] for _ in range(2)]
        draft = (await world.add(kind))["id"]
        picks = {key: [shown[1], draft, UNKNOWN, shown[0]]}
        saved = await world.call(
            "PATCH", f"homepage/sections/{section}", {"version": 1, "data": data[section] | picks}
        )
        assert saved.json()["data"][key] == picks[key]  # the admin still sees them all
        expected[section] = [shown[1], shown[0]]
    now = {s["type"]: s for s in (await world.call("GET", "homepage")).json()}
    places = [
        {"type": s["type"], "visible": True, "version": now[s["type"]]["version"]}
        for s in now.values()
    ]
    assert (await world.call("PUT", "homepage/order", {"sections": places})).status_code == 204
    page = {
        s["type"]: s["data"] for s in (await world.api.client.get("/api/v1/public/homepage")).json()
    }
    assert {name: page[name][keys[name][1]] for name in keys} == expected
