"""What is particular to destinations and routes."""

import asyncio
from typing import Any

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.core.ids import new_id
from tests.integration.content_data import (
    LANGTANG,
    make_media,
    media_uses,
    problem,
    region,
    settings_body,
)
from tests.integration.content_world import DAY, World, days

pytestmark = pytest.mark.usefixtures("site")
UNKNOWN = str(new_id())


async def test_destination_fields(world: World) -> None:
    ref = {"mediaId": UNKNOWN, "alt": "A mountain"}
    cases: list[tuple[dict[str, Any], str]] = [
        ({"summary": "Too short"}, "summary"),
        ({"description": "# Big heading"}, "description"),
        ({"description": "[x](javascript:alert(1))"}, "description"),
        ({"difficulty": "brutal"}, "difficulty"),
        ({"typicalDays": {"min": 9, "max": 8}}, "typicalDays.max"),
        ({"typicalDays": {"min": 0, "max": 8}}, "typicalDays.min"),
        ({"maxAltitudeM": 8850}, "maxAltitudeM"),
        ({"maxAltitudeM": 10**30}, "maxAltitudeM"),
        ({"maxAltitudeM": 5000.5}, "maxAltitudeM"),
        ({"bestSeasons": []}, "bestSeasons"),
        ({"bestSeasons": ["spring", "spring"]}, "bestSeasons"),
        ({"permits": ["Permit"] * 11}, "permits"),
        ({"popularity": None}, "popularity"),
        ({"popularity": 1001}, "popularity"),
        ({"regionId": UNKNOWN}, "regionId"),
        ({"coverImage": ref}, "coverImage.mediaId"),
        ({"gallery": [ref]}, "gallery.0.mediaId"),
        ({"gallery": [{"mediaId": UNKNOWN, "alt": ""}]}, "gallery.0.alt"),
        ({"fromPrice": None}, "fromPrice"),
        ({"packageCount": 3}, "packageCount"),
        ({"referenceRouteId": UNKNOWN}, "referenceRouteId"),
    ]
    for changes, path in cases:
        body = await world.body("destinations", **changes)
        response = await world.call("POST", "destinations", body)
        assert problem(response) == (422, "validation", [path]), changes


async def test_route_fields(world: World) -> None:
    place = (await world.add("destinations"))["id"]
    cases: list[tuple[dict[str, Any], str]] = [
        ({"day": 2}, "days.0.day"),
        ({"day": "1"}, "days.0.day"),
        ({"walkingHours": 3.25}, "days.0.walkingHours"),
        ({"walkingHours": 14.5}, "days.0.walkingHours"),
        ({"distanceKm": -1}, "days.0.distanceKm"),
        ({"stay": "tent"}, "days.0.stay"),
        ({"meals": ["lunch", "lunch"]}, "days.0.meals"),
        ({"coords": [48.85, 86.7]}, "days.0.coords.0"),
        ({"coords": [27.74]}, "days.0.coords.1"),
        ({"altitudeM": 9000}, "days.0.altitudeM"),
        ({"from": "x"}, "days.0.from"),
        ({"note": "x"}, "days.0.note"),
    ]
    for changes, path in cases:
        body = await world.body("routes", destinationId=place, days=[DAY | changes])
        response = await world.call("POST", "routes", body)
        assert problem(response) == (422, "validation", [path]), changes
    for fields, path in (
        ({"days": []}, "days"),
        ({"days": [DAY] * 61}, "days"),
        ({"distanceKm": 501}, "distanceKm"),
        ({"destinationId": UNKNOWN}, "destinationId"),
        ({"durationDays": 9}, "durationDays"),
    ):
        body = await world.body("routes", **{"destinationId": place} | fields)
        assert problem(await world.call("POST", "routes", body))[2] == [path], fields
    skipped = [DAY, DAY | {"day": 3}]
    body = await world.body("routes", destinationId=place, days=skipped)
    assert problem(await world.call("POST", "routes", body))[2] == ["days.1.day"]


async def test_the_length_of_a_route_is_worked_out(world: World) -> None:
    route = await world.add("routes", days=days(3), distanceKm=62.5)
    assert (route["durationDays"], route["distanceKm"], route["days"]) == (3, 62.5, days(3))
    changed = (await world.change("routes", route, days=days(5))).json()
    assert changed["durationDays"] == 5


async def test_the_reference_route_is_one_of_the_destination(world: World) -> None:
    route, other = await world.add("routes"), await world.add("routes")
    place = (await world.call("GET", f"destinations/{route['destinationId']}")).json()
    wrong = await world.change("destinations", place, referenceRouteId=other["id"])
    assert problem(wrong) == (422, "validation", ["referenceRouteId"])
    assert wrong.json()["fields"][0]["code"] == "mismatch"
    right = await world.change("destinations", place, referenceRouteId=route["id"])
    assert right.json()["referenceRouteId"] == route["id"]
    async with world.api.db.engine.connect() as conn:
        with pytest.raises(IntegrityError, match="fk_destinations_reference_route_id_routes"):
            await conn.execute(
                text("UPDATE destinations SET reference_route_id = :route WHERE id = :id"),
                {"route": other["id"], "id": place["id"]},
            )
    moved = await world.change("routes", route, destinationId=other["destinationId"])
    assert problem(moved) == (409, "in_use", ["destinationId"])


async def test_publishing_needs_a_published_route(world: World) -> None:
    route = await world.add("routes")
    place = (await world.call("GET", f"destinations/{route['destinationId']}")).json()
    place = (await world.change("destinations", place, referenceRouteId=route["id"])).json()
    refused = await world.move("destinations", place, "publish")
    assert problem(refused) == (422, "unpublished_dependency", ["referenceRouteId"])
    route = await world.act("routes", route, "publish")
    place = await world.act("destinations", place, "publish")
    assert problem(await world.move("routes", route, "archive"))[:2] == (409, "in_use")

    draft = await world.add("routes", destinationId=place["id"])
    wrong = await world.change("destinations", place, referenceRouteId=draft["id"])
    assert problem(wrong) == (422, "unpublished_dependency", ["referenceRouteId"])
    # A route taken back to draft does not stop the owner from correcting a text.
    await world.act("routes", route, "unpublish")
    fixed = await world.change("destinations", place, name="Corrected")
    assert fixed.status_code == 200, fixed.text


async def test_publishing_while_the_route_is_archived(world: World) -> None:
    for _ in range(5):
        route = await world.add("routes", publish=True)
        place = (await world.call("GET", f"destinations/{route['destinationId']}")).json()
        place = (await world.change("destinations", place, referenceRouteId=route["id"])).json()
        results = await asyncio.gather(
            world.move("destinations", place, "publish"), world.move("routes", route, "archive")
        )
        assert sorted(r.status_code for r in results) in ([200, 409], [200, 422])


async def test_what_others_point_at_is_not_deleted(world: World) -> None:
    await world.api.confirm_password()
    route = await world.add("routes")
    place = (await world.call("GET", f"destinations/{route['destinationId']}")).json()
    place = (await world.change("destinations", place, referenceRouteId=route["id"])).json()
    for path in (f"destinations/{place['id']}", f"routes/{route['id']}"):
        assert problem(await world.call("DELETE", path))[:2] == (409, "in_use")
    await world.change("destinations", place, referenceRouteId=None)
    for path in (f"routes/{route['id']}", f"destinations/{place['id']}"):
        assert (await world.call("DELETE", path)).status_code == 204


async def test_a_region_with_destinations_stays(world: World) -> None:
    await world.add("destinations")
    body = settings_body(regions=[region(LANGTANG, "langtang")]) | {"version": 1}
    refused = await world.call("PUT", "site-settings", body)
    assert problem(refused) == (409, "in_use", ["regions"])


async def test_images_of_a_destination(world: World) -> None:
    cover, picture = await make_media(world.api), await make_media(world.api)
    refs = [{"mediaId": image, "alt": "Prayer flags in the wind"} for image in (cover, picture)]
    place = await world.add("destinations", coverImage=refs[0], gallery=refs[::-1])
    assert (place["coverImage"], place["gallery"]) == (refs[0], refs[::-1])
    (use,) = await media_uses(world.api, world.admin, picture)
    assert use["id"] == place["id"]
    await world.api.confirm_password()
    assert (await world.call("DELETE", f"media/{picture}")).status_code == 409
    assert (await world.call("DELETE", f"destinations/{place['id']}")).status_code == 204
    assert (await world.call("DELETE", f"media/{picture}")).status_code == 204


async def test_filters(world: World) -> None:
    here = await world.add("destinations", regionId=LANGTANG, difficulty="easy")
    await world.add("destinations")
    route = await world.add("routes", destinationId=here["id"])
    await world.add("routes")
    for path, params, expected in (
        ("destinations", {"regionId": LANGTANG}, here),
        ("destinations", {"difficulty": "easy"}, here),
        ("routes", {"destinationId": here["id"]}, route),
    ):
        found = (await world.call("GET", path, **params)).json()
        assert [item["id"] for item in found["items"]] == [expected["id"]]
