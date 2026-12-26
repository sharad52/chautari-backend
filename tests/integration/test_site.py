"""Site settings, regions and the homepage (frontend requirements §10a)."""

import asyncio
from typing import Any

import httpx
import pytest

from app.core.errors import ConflictError
from app.core.ids import new_id
from tests.integration.conftest import Api, EnrolledAdmin
from tests.integration.content_data import (
    EVEREST,
    LANGTANG,
    audit_entries,
    make_media,
    media_uses,
    problem,
    region,
    sections,
    settings_body,
    start_site,
)

SETTINGS, HOMEPAGE = "/api/v1/admin/site-settings", "/api/v1/admin/homepage"
PUBLIC = "/api/v1/public"


@pytest.fixture
async def hero_image(api: Api) -> str:
    return await start_site(api)


async def put(api: Api, admin: EnrolledAdmin, version: int = 1, **changes: Any) -> httpx.Response:
    body = settings_body(**changes) | {"version": version}
    return await api.client.put(SETTINGS, json=body, headers=admin.auth)


async def test_before_the_site_is_set_up(api: Api, signed_in_admin: EnrolledAdmin) -> None:
    assert (await api.client.get(f"{PUBLIC}/site-settings")).status_code == 404
    assert (await api.client.get(SETTINGS, headers=signed_in_admin.auth)).status_code == 404
    assert (await put(api, signed_in_admin)).status_code == 404
    for path in ("homepage", "regions"):
        assert (await api.client.get(f"{PUBLIC}/{path}")).json() == []


@pytest.mark.usefixtures("hero_image")
async def test_setting_up_twice_is_refused(api: Api) -> None:
    with pytest.raises(ConflictError):
        await start_site(api)


@pytest.mark.usefixtures("hero_image")
async def test_settings_are_replaced_and_live_at_once(
    api: Api, signed_in_admin: EnrolledAdmin
) -> None:
    logo, share = await make_media(api), await make_media(api, "The ridge at dawn")
    body = settings_body(
        siteName="New name",
        logo={"mediaId": logo, "alt": "Our logo"},
        defaultSeo=settings_body()["defaultSeo"] | {"ogImageId": share},
        contact={"whatsapp": "+9779812345678"},
        notice="Closed on Saturday",
    )
    saved = await api.client.put(SETTINGS, json=body | {"version": 1}, headers=signed_in_admin.auth)
    assert saved.status_code == 200, saved.text
    after = saved.json()
    assert {key: after[key] for key in body} == body
    assert (after["version"], after["updatedBy"]) == (2, signed_in_admin.id)
    assert (await api.client.get(SETTINGS, headers=signed_in_admin.auth)).json() == after

    seen = (await api.client.get(f"{PUBLIC}/site-settings")).json()
    assert not {"version", "updatedAt", "updatedBy", "regions"} & set(seen)
    assert (seen["siteName"], seen["notice"]) == ("New name", "Closed on Saturday")
    assert seen["contact"] == {"whatsapp": "+9779812345678"}  # nothing null, nothing old
    assert (seen["logo"]["alt"], seen["logo"]["width"]) == ("Our logo", 1600)
    assert seen["logo"]["url"].endswith(".jpg")
    assert seen["defaultSeo"]["ogImage"]["alt"] == "The ridge at dawn"
    assert "ogImageId" not in seen["defaultSeo"]
    assert seen["pageVideos"] == body["pageVideos"]

    expected = [{"type": "siteSettings", "id": "site", "title": "New name"}]
    assert await media_uses(api, signed_in_admin, logo) == expected
    assert await media_uses(api, signed_in_admin, share) == expected


@pytest.mark.usefixtures("hero_image")
async def test_a_stale_version_changes_nothing(api: Api, signed_in_admin: EnrolledAdmin) -> None:
    results = await asyncio.gather(
        *(put(api, signed_in_admin, siteName=name) for name in ("One name", "Two names"))
    )
    assert sorted(r.status_code for r in results) == [200, 409]
    (winner,) = [r.json() for r in results if r.status_code == 200]
    (loser,) = [r.json() for r in results if r.status_code == 409]
    assert (loser["code"], loser["current"]) == ("version_conflict", winner)


@pytest.mark.usefixtures("hero_image")
async def test_settings_rules(api: Api, signed_in_admin: EnrolledAdmin) -> None:
    link = {"label": "Bad", "href": "/x"}
    unknown = str(new_id())
    police = {"label": "Police", "number": "100"}
    video = {"youtubeId": "-gbfB3OKxis", "title": "On the trail"}
    seo = settings_body()["defaultSeo"]
    cases: list[tuple[dict[str, Any], str]] = [
        ({"siteName": "x"}, "siteName"),
        ({"siteName": "<b>Name</b>"}, "siteName"),
        ({"status": "published"}, "status"),
        ({"updatedBy": None}, "updatedBy"),
        ({"defaultSeo": {"title": "Ok title", "description": "short"}}, "defaultSeo.description"),
        ({"contact": {"phone": "9812345678"}}, "contact.phone"),
        ({"contact": {"email": "nobody"}}, "contact.email"),
        ({"contact": {"fax": "1"}}, "contact.fax"),
        ({"social": {"x": "http://example.com"}}, "social.x"),
        ({"social": {"x": "/path"}}, "social.x"),
        ({"navLinks": [link] * 9}, "navLinks"),
        ({"footerLinks": [link | {"href": "javascript:alert(1)"}]}, "footerLinks.0.href"),
        ({"footerLinks": [link | {"href": "//evil.example"}]}, "footerLinks.0.href"),
        (
            {"emergencyNumbers": [police | {"number": "+100"}]},
            "emergencyNumbers.0.number",
        ),
        ({"regions": []}, "regions"),
        ({"regions": [region(EVEREST, "everest", 1000)]}, "regions.0.position"),
        ({"regions": [region(EVEREST, "a-b-c"), region(EVEREST, "abc")]}, "regions.1.id"),
        ({"regions": [region(EVEREST, "abc"), region(LANGTANG, "abc")]}, "regions.1.slug"),
        ({"notice": "x" * 201}, "notice"),
        (
            {"pageVideos": {"guides": {"youtubeId": "short", "title": "Ok"}}},
            "pageVideos.guides.youtubeId",
        ),
        ({"pageVideos": {"home": video}}, "pageVideos.home"),
        ({"logo": {"mediaId": unknown, "alt": "Our logo"}}, "logo"),
        ({"logo": {"mediaId": unknown, "alt": "x"}}, "logo.alt"),
        (
            {"defaultSeo": seo | {"ogImageId": unknown}},
            "defaultSeo.ogImageId",
        ),
    ]
    for changes, path in cases:
        response = await put(api, signed_in_admin, **changes)
        assert problem(response) == (422, "validation", [path]), changes
    assert (await api.client.get(SETTINGS, headers=signed_in_admin.auth)).json()["version"] == 1


@pytest.mark.usefixtures("hero_image")
async def test_regions_can_be_added_renamed_swapped_and_removed(
    api: Api, signed_in_admin: EnrolledAdmin
) -> None:
    mustang = str(new_id())
    changed = [
        region(EVEREST, "langtang", 2),  # two regions trade slugs
        region(LANGTANG, "everest", 1),
        region(mustang, "mustang", 0, summary="Rain-shadow desert"),
    ]
    assert (await put(api, signed_in_admin, regions=changed)).status_code == 200
    found = (await api.client.get(f"{PUBLIC}/regions")).json()
    assert found == [changed[2], changed[1], changed[0]]
    only = [region(mustang, "mustang")]
    assert (await put(api, signed_in_admin, 2, regions=only)).status_code == 200
    assert [r["id"] for r in (await api.client.get(f"{PUBLIC}/regions")).json()] == [mustang]


async def test_the_homepage_shows_visible_sections_in_order(api: Api, hero_image: str) -> None:
    found = (await api.client.get(f"{PUBLIC}/homepage")).json()
    assert [s["type"] for s in found] == [s["type"] for s in sections(hero_image) if s["visible"]]
    assert {frozenset(s) for s in found} == {frozenset({"type", "position", "data"})}
    image = found[0]["data"]["image"]
    assert (image["alt"], image["width"]) == ("Machhapuchhre at sunrise", 1600)
    assert "mediaId" not in image


async def section(api: Api, admin: EnrolledAdmin, kind: str) -> dict[str, Any]:
    listed = await api.client.get(HOMEPAGE, headers=admin.auth)
    (found,) = [s for s in listed.json() if s["type"] == kind]
    result: dict[str, Any] = found
    return result


async def test_a_section_can_be_edited(
    api: Api, signed_in_admin: EnrolledAdmin, hero_image: str
) -> None:
    image = await make_media(api)
    data = sections(image)[0]["data"] | {"title": "Walk with us"}
    url = f"{HOMEPAGE}/sections/hero"
    saved = await api.client.patch(
        url, json={"version": 1, "data": data}, headers=signed_in_admin.auth
    )
    assert saved.status_code == 200, saved.text
    after = saved.json()
    assert (after["data"], after["version"], after["position"]) == (data, 2, 0)
    assert after["updatedBy"] == signed_in_admin.id
    assert after == await section(api, signed_in_admin, "hero")
    assert await media_uses(api, signed_in_admin, hero_image) == []
    assert await media_uses(api, signed_in_admin, image) == [
        {"type": "homepage", "id": "hero", "title": "hero"}
    ]
    stale = await api.client.patch(
        url, json={"version": 1, "data": data}, headers=signed_in_admin.auth
    )
    assert (stale.status_code, stale.json()["current"]) == (409, after)


async def test_section_rules(api: Api, signed_in_admin: EnrolledAdmin, hero_image: str) -> None:
    data = {s["type"]: s["data"] for s in sections(hero_image)}
    unknown = {"mediaId": str(new_id()), "alt": "Some image"}
    search = {"label": "Everest", "href": "https://example.com"}
    cases: list[tuple[str, dict[str, Any], str]] = [
        ("hero", {"title": "x"}, "data.title"),
        ("hero", {"image": None}, "data.image"),
        ("hero", {"image": unknown}, "data.image"),
        ("hero", {"popularSearches": [search]}, "data.popularSearches.0.href"),
        ("hero", {"limit": 3}, "data.limit"),
        ("nextDepartures", {"limit": 13}, "data.limit"),
        ("nextDepartures", {"limit": "3"}, "data.limit"),
        ("valueProps", {"items": []}, "data.items"),
        ("howItWorks", {"steps": [{"title": "One", "body": ""}]}, "data.steps"),
        ("popularDestinations", {"destinationIds": ["x"]}, "data.destinationIds.0"),
        ("guidesCta", {"points": ["Fine"] * 6}, "data.points"),
        ("faq", {"title": "<i>x</i>"}, "data.title"),
    ]
    for kind, changes, path in cases:
        response = await api.client.patch(
            f"{HOMEPAGE}/sections/{kind}",
            json={"version": 1, "data": data[kind] | changes},
            headers=signed_in_admin.auth,
        )
        assert problem(response) == (422, "validation", [path]), (kind, changes)
    for body in ({"data": data["faq"]}, {"version": 1, "data": data["faq"], "visible": True}):
        response = await api.client.patch(
            f"{HOMEPAGE}/sections/faq", json=body, headers=signed_in_admin.auth
        )
        assert response.status_code == 422
    for unknown_type in ("banner", "%00"):
        missing = await api.client.patch(
            f"{HOMEPAGE}/sections/{unknown_type}",
            json={"version": 1, "data": {}},
            headers=signed_in_admin.auth,
        )
        assert missing.status_code == 404


def order_of(
    kinds: list[str], hidden: tuple[str, ...] = (), versions: dict[str, int] | None = None
) -> dict[str, Any]:
    return {
        "sections": [
            {"type": kind, "visible": kind not in hidden, "version": (versions or {}).get(kind, 1)}
            for kind in kinds
        ]
    }


async def test_the_order_and_visibility_of_all_sections(
    api: Api, signed_in_admin: EnrolledAdmin, hero_image: str
) -> None:
    kinds = [s["type"] for s in sections(hero_image)]
    turned = [kinds[0], *reversed(kinds[1:])]
    url, auth = f"{HOMEPAGE}/order", signed_in_admin.auth
    done = await api.client.put(url, json=order_of(turned, ("regions",)), headers=auth)
    assert done.status_code == 204, done.text
    listed = (await api.client.get(HOMEPAGE, headers=auth)).json()
    assert [s["type"] for s in listed] == turned
    assert [s["position"] for s in listed] == list(range(9))
    assert {s["version"] for s in listed} == {2}
    seen = [s["type"] for s in (await api.client.get(f"{PUBLIC}/homepage")).json()]
    assert seen == [kind for kind in turned if kind != "regions"]

    stale = await api.client.put(
        url, json=order_of(kinds, versions=dict.fromkeys(kinds, 2) | {"faq": 1}), headers=auth
    )
    assert (stale.status_code, stale.json()["code"]) == (409, "version_conflict")
    assert stale.json()["current"] == listed

    for bad in (
        order_of(kinds[:-1]),
        order_of([*kinds[:-1], kinds[1]]),
        order_of([kinds[1], kinds[0], *kinds[2:]]),
        order_of(kinds, hidden=("hero",)),
        order_of([*kinds[:-1], "banner"]),
    ):
        response = await api.client.put(url, json=bad, headers=auth)
        assert (response.status_code, response.json()["code"]) == (422, "validation"), bad
    assert (await api.client.get(HOMEPAGE, headers=auth)).json() == listed


async def test_changes_are_audited(
    api: Api, signed_in_admin: EnrolledAdmin, hero_image: str
) -> None:
    await put(api, signed_in_admin, tagline="New", contact={"email": "new@example.com"})
    kinds = [s["type"] for s in sections(hero_image)]
    auth = signed_in_admin.auth
    moved = [kinds[0], kinds[2], kinds[1], *kinds[3:]]
    order = order_of(moved, hidden=("regions", "testimonials", "faq"))
    await api.client.put(f"{HOMEPAGE}/order", json=order, headers=auth)
    body = {"version": 2, "data": {"title": "Ask us", "faqIds": []}}
    await api.client.patch(f"{HOMEPAGE}/sections/faq", json=body, headers=auth)
    (settings,) = [
        e
        for e in await audit_entries(api, signed_in_admin, "site_settings")
        if e["action"] == "site_settings.update"
    ]
    assert settings["changes"] == [
        {"path": "tagline", "from": "Treks in Nepal", "to": "New"},
        {"path": "contact", "redacted": True},
    ]
    entries = await audit_entries(api, signed_in_admin, "homepage")
    assert [(e["action"], e["entityId"]) for e in entries] == [
        ("homepage.reorder", None),
        ("homepage.update", "faq"),
    ]
    assert entries[0]["changes"] == [
        {"path": "order", "from": kinds, "to": moved},
        {
            "path": "hidden",
            "from": ["testimonials", "faq"],
            "to": ["regions", "testimonials", "faq"],
        },
    ]
