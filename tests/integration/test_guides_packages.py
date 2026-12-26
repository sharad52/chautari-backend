"""What is particular to guides and packages, and what must be published first."""

import asyncio
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.core.ids import new_id
from app.modules.content.repository import ContentRepository
from tests.integration.content_data import audit_entries, make_media, media_uses, problem
from tests.integration.content_world import World, days

pytestmark = pytest.mark.usefixtures("site")
UNKNOWN = str(new_id())


async def test_guide_fields(world: World) -> None:
    cases: list[tuple[dict[str, Any], str]] = [
        ({"languages": []}, "languages"),
        ({"languages": ["en", "en"]}, "languages"),
        ({"languages": ["EN"]}, "languages.0"),
        ({"yearsExperience": 61}, "yearsExperience"),
        ({"availability": "maybe"}, "availability"),
        ({"licenceNumber": "x"}, "licenceNumber"),
        ({"contact": {"phone": "981"}}, "contact.phone"),
        ({"contact": {"email": "none"}}, "contact.email"),
        ({"contact": {"viber": "x"}}, "contact.viber"),
        ({"bio": "<i>x</i>"}, "bio"),
        ({"destinationIds": [UNKNOWN]}, "destinationIds.0"),
        ({"destinationIds": [UNKNOWN, UNKNOWN]}, "destinationIds"),
        ({"photo": {"mediaId": UNKNOWN, "alt": "A smile"}}, "photo.mediaId"),
    ]
    for changes, path in cases:
        response = await world.call("POST", "guides", await world.body("guides", **changes))
        assert problem(response) == (422, "validation", [path]), changes


async def test_a_guide_with_everything(world: World) -> None:
    places = [(await world.add("destinations"))["id"] for _ in range(2)]
    photo = {"mediaId": await make_media(world.api), "alt": "Pasang on the trail"}
    contact = {"phone": "+9779812345678", "email": "pasang@example.com"}
    given: dict[str, Any] = {
        "destinationIds": places[::-1],
        "photo": photo,
        "licenceNumber": "NTB-1234",
        "contact": contact,
    }
    guide = await world.add("guides", **given)
    assert {name: guide[name] for name in given} == given
    (use,) = await media_uses(world.api, world.admin, photo["mediaId"])
    assert (use["type"], use["title"]) == ("guide", guide["name"])
    guide = (await world.change("guides", guide, destinationIds=places[:1], contact={})).json()
    assert (guide["destinationIds"], guide["contact"]) == (places[:1], {})


async def test_licence_and_contact_stay_out_of_the_audit_log(world: World) -> None:
    guide = await world.add("guides")
    secret = {"licenceNumber": "NTB-1234", "contact": {"phone": "+9779812345678"}}
    await world.change("guides", guide, **secret)
    entries = await audit_entries(world.api, world.admin, "guide")
    assert entries[1]["changes"] == [
        {"path": "licenceNumber", "redacted": True},
        {"path": "contact", "redacted": True},
    ]


async def test_package_fields(world: World) -> None:
    route = await world.add("routes", publish=True, days=days(8))
    here = {"destinationId": route["destinationId"], "routeId": route["id"]}
    price = {"amount": 1000, "currency": "USD"}
    cases: list[tuple[dict[str, Any], str]] = [
        ({"title": "Tiny"}, "title"),
        ({"durationDays": 7}, "durationDays"),  # the route alone takes 8
        ({"durationDays": 61}, "durationDays"),
        ({"pricePerPerson": price | {"amount": 0}}, "pricePerPerson.amount"),
        ({"pricePerPerson": price | {"amount": 10.5}}, "pricePerPerson.amount"),
        ({"pricePerPerson": price | {"amount": 10.0}}, "pricePerPerson.amount"),
        ({"pricePerPerson": price | {"amount": "10"}}, "pricePerPerson.amount"),
        ({"pricePerPerson": price | {"amount": 100_000_001}}, "pricePerPerson.amount"),
        ({"pricePerPerson": price | {"currency": "EUR"}}, "pricePerPerson.currency"),
        ({"groupSize": {"min": 5, "max": 4}}, "groupSize.max"),
        ({"groupSize": {"min": 1, "max": 31}}, "groupSize.max"),
        ({"included": ["x"]}, "included.0"),
        ({"notIncluded": ["Fine"] * 31}, "notIncluded"),
        ({"cancellationPolicy": "> quote"}, "cancellationPolicy"),
        ({"guideIds": [str(new_id()) for _ in range(6)]}, "guideIds"),
        ({"guideIds": [UNKNOWN]}, "guideIds.0"),
        ({"destinationId": UNKNOWN}, "destinationId"),
        ({"routeId": UNKNOWN}, "routeId"),
        ({"bookingCount": 1}, "bookingCount"),
    ]
    for changes, path in cases:
        body = await world.body("packages", **here | changes)
        status, code, paths = problem(await world.call("POST", "packages", body))
        assert (status, code) == (422, "validation"), changes
        assert path in paths, changes


async def test_the_route_is_one_of_the_destination(world: World) -> None:
    package, other = await world.add("packages"), await world.add("routes", publish=True)
    wrong = await world.change("packages", package, routeId=other["id"])
    assert problem(wrong) == (422, "validation", ["routeId"])
    assert wrong.json()["fields"][0]["code"] == "mismatch"
    wrong = await world.change("packages", package, destinationId=other["destinationId"])
    assert problem(wrong) == (422, "validation", ["routeId"])
    both = {"routeId": other["id"], "destinationId": other["destinationId"]}
    assert (await world.change("packages", package, **both)).status_code == 200
    async with world.api.db.engine.connect() as conn:
        with pytest.raises(IntegrityError, match="fk_packages_route_id_routes"):
            await conn.execute(
                text("UPDATE packages SET destination_id = :place"),
                {"place": package["destinationId"]},
            )


async def test_the_first_guide_leads(world: World) -> None:
    guides = [(await world.add("guides"))["id"] for _ in range(3)]
    package = await world.add("packages", guideIds=guides)
    assert package["guideIds"] == guides
    package = (await world.change("packages", package, guideIds=guides[::-1])).json()
    assert package["guideIds"] == guides[::-1]
    found = (await world.call("GET", "packages", guideId=guides[1])).json()["items"]
    assert [item["id"] for item in found] == [package["id"]]


async def test_what_a_destination_shows_of_its_packages(world: World) -> None:
    package = await world.add("packages")
    place = package["destinationId"]
    route = package["routeId"]
    same = {"destinationId": place, "routeId": route}
    now = await world.get("destinations", place)
    assert (now["fromPrice"], now["packageCount"], now["bookingCount"]) == (None, 1, 0)
    for amount, currency in ((90_000, "USD"), (80_000, "USD"), (1_000, "NPR")):
        price = {"amount": amount, "currency": currency}
        await world.add("packages", publish=True, pricePerPerson=price, **same)
    now = await world.get("destinations", place)
    assert now["fromPrice"] == {"amount": 80_000, "currency": "USD"}
    assert now["packageCount"] == 4


async def test_publishing_a_package_needs_all_its_parts(world: World) -> None:
    route = await world.add("routes")
    guides = [await world.add("guides", publish=True), await world.add("guides")]
    package = await world.add(
        "packages",
        destinationId=route["destinationId"],
        routeId=route["id"],
        guideIds=[guide["id"] for guide in guides],
    )
    refused = await world.move("packages", package, "publish")
    parts = ["destinationId", "routeId", "guideIds.1"]
    assert problem(refused) == (422, "unpublished_dependency", parts)
    place = await world.get("destinations", route["destinationId"])
    place = await world.act("destinations", place, "publish")
    route = await world.act("routes", route, "publish")
    guides[1] = await world.act("guides", guides[1], "publish")
    package = await world.act("packages", package, "publish")

    used = [("destinations", place), ("routes", route), ("guides", guides[0])]
    for kind, item in used:
        assert problem(await world.move(kind, item, "archive"))[:2] == (409, "in_use"), kind
    draft = await world.add("guides")
    wrong = await world.change("packages", package, guideIds=[guides[0]["id"], draft["id"]])
    assert problem(wrong) == (422, "unpublished_dependency", ["guideIds.1"])
    await world.act("packages", package, "archive")
    for kind, item in used:
        await world.act(kind, item, "archive")


async def test_what_a_package_points_at_is_not_deleted(world: World) -> None:
    await world.api.confirm_password()
    guide = await world.add("guides")
    place = (await world.add("destinations"))["id"]
    route = await world.add("routes", destinationId=place)
    package = await world.add(
        "packages", destinationId=place, routeId=route["id"], guideIds=[guide["id"]]
    )
    others = (f"guides/{guide['id']}", f"routes/{route['id']}", f"destinations/{place}")
    for path in others:
        assert problem(await world.call("DELETE", path))[:2] == (409, "in_use"), path
    for path in (f"packages/{package['id']}", *others):
        assert (await world.call("DELETE", path)).status_code == 204, path


@pytest.mark.parametrize("kind", ["destinations", "routes", "guides"])
async def test_publishing_while_a_part_is_archived(world: World, kind: str) -> None:
    """Never a published package with an archived part."""
    for _ in range(4):
        guide = await world.add("guides", publish=True)
        package = await world.add("packages", guideIds=[guide["id"]])
        parts = {
            "destinations": package["destinationId"],
            "routes": package["routeId"],
            "guides": guide["id"],
        }
        part = await world.get(kind, parts[kind])
        results = await asyncio.gather(
            world.move("packages", package, "publish"), world.move(kind, part, "archive")
        )
        assert sorted(r.status_code for r in results) in ([200, 409], [200, 422])


async def test_filters_and_sorts(world: World) -> None:
    place = await world.add("destinations", publish=True)
    first = await world.add("guides", yearsExperience=3, languages=["en", "de"])
    second = await world.add(
        "guides", yearsExperience=20, availability="limited", destinationIds=[place["id"]]
    )
    cheap = {"amount": 1, "currency": "USD"}
    one = await world.add("packages", destinationId=place["id"], durationDays=12)
    two = await world.add("packages", durationDays=5, pricePerPerson=cheap)
    for path, params, expected in (
        ("guides", {"language": "de"}, [first]),
        ("guides", {"destinationId": place["id"]}, [second]),
        ("guides", {"availability": "limited"}, [second]),
        ("guides", {"sort": "experience"}, [first, second]),
        ("guides", {"sort": "-experience"}, [second, first]),
        ("packages", {"destinationId": place["id"]}, [one]),
        ("packages", {"sort": "duration"}, [two, one]),
        ("packages", {"sort": "price"}, [two, one]),
        ("packages", {"sort": "-price"}, [one, two]),
    ):
        found = (await world.call("GET", path, **params)).json()
        assert [item["id"] for item in found["items"]] == [e["id"] for e in expected], params


@pytest.mark.parametrize(
    ("kind", "change"),
    [("routes", "slug"), ("routes", "name"), ("guides", "slug"), ("destinations", "slug")],
)
async def test_two_saves_that_overlap_both_succeed(
    world: World, monkeypatch: pytest.MonkeyPatch, kind: str, change: str
) -> None:
    """One item takes another while the address of that one changes. The pause makes them
    overlap; without care the database ends one of them as a deadlock."""
    save = ContentRepository.save

    async def slowly(self: ContentRepository[Any], item: Any) -> None:
        await asyncio.sleep(0.2)
        await save(self, item)

    if kind == "destinations":
        route = await world.add("routes", publish=True)
        user_kind, user = "destinations", await world.get("destinations", route["destinationId"])
        user = await world.act("destinations", user, "publish")
        taken, link = route, {"referenceRouteId": route["id"], "slug": "a-new-address"}
        kind = "routes"
    else:
        user_kind, user = "packages", await world.add("packages", publish=True)
        if kind == "routes":
            taken = await world.add("routes", publish=True, destinationId=user["destinationId"])
            link = {"routeId": taken["id"]}
        else:
            taken = await world.add("guides", publish=True)
            link = {"guideIds": [taken["id"]]}
    monkeypatch.setattr(ContentRepository, "save", slowly)
    results = await asyncio.gather(
        world.change(user_kind, user, **link),
        world.change(kind, taken, **{change: "another-name"}),
        return_exceptions=True,
    )
    assert [getattr(r, "status_code", r) for r in results] == [200, 200]
