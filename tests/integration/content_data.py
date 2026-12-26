"""Valid bodies for the content endpoints, and small helpers the content tests share."""

from typing import Any

import httpx

from app.core.ids import new_id
from app.modules.media.models import Media
from app.modules.site.schemas import HomepageStart, SiteSettingsFields
from app.modules.site.service import SiteService
from tests.integration.conftest import Api, EnrolledAdmin

EVEREST, LANGTANG = str(new_id()), str(new_id())
TITLE_BODY = {"title": "Clear prices", "body": "Every package shows its price."}


async def make_media(api: Api, alt: str = "Sunrise over the ridge") -> str:
    """An image in the library, without a file behind it."""
    media_id = new_id()
    async with api.db.sessionmaker() as session:
        session.add(
            Media(
                id=media_id,
                storage_key=f"media/{media_id.hex}.jpg",
                upload_sha256=media_id.hex * 2,
                filename="a.jpg",
                mime_type="image/jpeg",
                bytes=10,
                width=1600,
                height=1067,
                blur_data_url=None,
                default_alt=alt,
                created_at=api.clock.now(),
            )
        )
        await session.commit()
    return str(media_id)


async def media_uses(api: Api, admin: EnrolledAdmin, media_id: str) -> list[dict[str, str]]:
    found = await api.client.get(f"/api/v1/admin/media/{media_id}", headers=admin.auth)
    result: list[dict[str, str]] = found.json()["usedBy"]
    return result


def region(region_id: str, slug: str, position: int = 0, **changes: Any) -> dict[str, Any]:
    fields = {"id": region_id, "slug": slug, "name": slug.title(), "summary": ""}
    return fields | {"position": position} | changes


def settings_body(**changes: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "siteName": "Himalayan Stories",
        "tagline": "Treks in Nepal",
        "logo": None,
        "defaultSeo": {
            "title": "Treks in Nepal",
            "description": "Routes, guides and clear prices for treks in Nepal.",
        },
        "contact": {"email": "hello@example.com", "phone": "+9770000000000"},
        "social": {"facebook": "https://example.com/facebook"},
        "navLinks": [{"label": "Packages", "href": "/packages"}],
        "footerLinks": [{"label": "Blog", "href": "https://example.com/blog"}],
        "footerAbout": "Every trail has a story.",
        "emergencyNumbers": [{"label": "Police", "number": "100"}],
        "regions": [region(EVEREST, "everest"), region(LANGTANG, "langtang", 1)],
        "notice": None,
        "pageVideos": {"guides": {"youtubeId": "-gbfB3OKxis", "title": "On the trail"}},
    }
    return body | changes


def sections(hero_image: str) -> list[dict[str, Any]]:
    """The nine homepage sections, in order."""
    data: dict[str, dict[str, Any]] = {
        "hero": {
            "eyebrow": "Trekking in Nepal",
            "title": "Trek Nepal",
            "lead": "",
            "image": {"mediaId": hero_image, "alt": "Machhapuchhre at sunrise"},
            "searchPlaceholder": "Try Everest",
            "popularSearches": [{"label": "Everest", "href": "/destinations?region=everest"}],
        },
        "popularDestinations": {"title": "Popular routes", "lead": "", "destinationIds": []},
        "nextDepartures": {"title": "Next departures", "lead": "", "limit": 3},
        "valueProps": {"title": "Why plan with us", "items": [TITLE_BODY]},
        "regions": {"title": "Treks by region", "lead": ""},
        "howItWorks": {"title": "How it works", "steps": [TITLE_BODY, TITLE_BODY]},
        "guidesCta": {
            "title": "Meet the guides",
            "body": "",
            "points": [],
            "ctaLabel": "Meet them",
        },
        "testimonials": {"title": "What trekkers say", "testimonialIds": []},
        "faq": {"title": "Questions", "faqIds": []},
    }
    return [
        {"type": kind, "data": value, "position": n, "visible": kind not in {"testimonials", "faq"}}
        for n, (kind, value) in enumerate(data.items())
    ]


async def start_site(api: Api) -> str:
    """What `chautari site:init` does. The hero image's id."""
    image = await make_media(api)
    async with api.db.sessionmaker() as session:
        await SiteService(session, api.services).initialise(
            SiteSettingsFields.model_validate(settings_body()),
            [HomepageStart.model_validate(section) for section in sections(image)],
        )
        await session.commit()
    return image


async def audit_entries(api: Api, admin: EnrolledAdmin, entity_type: str) -> list[dict[str, Any]]:
    """Oldest first."""
    params: dict[str, Any] = {"entityType": entity_type, "pageSize": 100}
    found = await api.client.get("/api/v1/admin/audit-logs", params=params, headers=admin.auth)
    items: list[dict[str, Any]] = found.json()["items"]
    return items[::-1]


def problem(response: httpx.Response) -> tuple[int, str, list[str]]:
    """Status, code and the paths of the wrong fields."""
    body = response.json()
    return response.status_code, body["code"], [f["path"] for f in body.get("fields", [])]
