"""Creates content through the admin API, with everything it needs around it."""

from itertools import count
from typing import Any

import httpx

from tests.integration.conftest import Api, EnrolledAdmin
from tests.integration.content_data import EVEREST

DAY = {
    "day": 1,
    "title": "Lukla to Phakding",
    "description": "",
    "from": "Lukla",
    "to": "Phakding",
    "altitudeM": 2610,
    "walkingHours": 3.5,
    "distanceKm": None,
    "stay": "teahouse",
    "meals": ["breakfast", "dinner"],
    "coords": [27.74, 86.713],
}


def days(number: int) -> list[dict[str, Any]]:
    return [DAY | {"day": n + 1} for n in range(number)]


class World:
    """`kind` is the path under /admin, such as "destinations"."""

    def __init__(self, api: Api, admin: EnrolledAdmin) -> None:
        self.api = api
        self.admin = admin
        self.numbers = count(1)

    async def call(self, method: str, path: str, json: Any = None, **params: Any) -> httpx.Response:
        return await self.api.client.request(
            method, f"/api/v1/admin/{path}", json=json, params=params, headers=self.admin.auth
        )

    async def body(self, kind: str, **changes: Any) -> dict[str, Any]:
        number = next(self.numbers)
        build = getattr(self, f"_{kind}")
        body: dict[str, Any] = await build(number, changes)
        return body | changes

    async def _destinations(self, number: int, _changes: dict[str, Any]) -> dict[str, Any]:
        return {
            "slug": f"destination-{number}",
            "name": f"Destination {number}",
            "regionId": EVEREST,
            "summary": "High trails and quiet villages.",
            "difficulty": "moderate",
            "typicalDays": {"min": 8, "max": 12},
            "maxAltitudeM": 5364,
            "bestSeasons": ["spring", "autumn"],
            "startPoint": "Lukla",
            "endPoint": "Lukla",
        }

    async def _routes(self, number: int, changes: dict[str, Any]) -> dict[str, Any]:
        place = changes.get("destinationId") or (await self.add("destinations"))["id"]
        return {
            "slug": f"route-{number}",
            "name": f"Route {number}",
            "destinationId": place,
            "days": days(2),
        }

    async def _guides(self, number: int, _changes: dict[str, Any]) -> dict[str, Any]:
        return {
            "slug": f"guide-{number}",
            "name": f"Guide {number}",
            "languages": ["ne", "en"],
            "yearsExperience": 7,
            "availability": "available",
        }

    async def _packages(self, number: int, changes: dict[str, Any]) -> dict[str, Any]:
        """Of a published destination and route, so that it can be published."""
        place = changes.get("destinationId")
        place = place or (await self.add("destinations", publish=True))["id"]
        route = changes.get("routeId")
        route = route or (await self.add("routes", publish=True, destinationId=place))["id"]
        return {
            "slug": f"package-{number}",
            "title": f"Package {number}",
            "destinationId": place,
            "routeId": route,
            "durationDays": 9,
            "pricePerPerson": {"amount": 125_000, "currency": "USD"},
            "groupSize": {"min": 2, "max": 10},
        }

    async def _pages(self, number: int, _changes: dict[str, Any]) -> dict[str, Any]:
        return {"slug": f"page-{number}", "title": f"Page {number}", "body": "Some **words**."}

    async def _faqs(self, number: int, _changes: dict[str, Any]) -> dict[str, Any]:
        return {
            "question": f"Question number {number}?",
            "answer": "Yes, every day.",
            "scope": {"type": "general"},
            "category": "booking",
        }

    async def _testimonials(self, number: int, _changes: dict[str, Any]) -> dict[str, Any]:
        """With consent, so that it can be published."""
        return {
            "authorName": f"Anna {number}",
            "authorCountry": "DE",
            "quote": "We felt safe the whole way up.",
            "tripMonth": "2026-10",
            "consent": {"givenAt": "2026-11-20", "method": "email"},
        }

    async def get(self, kind: str, item_id: str) -> dict[str, Any]:
        found = await self.call("GET", f"{kind}/{item_id}")
        assert found.status_code == 200, found.text
        item: dict[str, Any] = found.json()
        return item

    async def add(self, kind: str, *, publish: bool = False, **changes: Any) -> dict[str, Any]:
        made = await self.call("POST", kind, await self.body(kind, **changes))
        assert made.status_code == 201, made.text
        item: dict[str, Any] = made.json()
        return await self.act(kind, item, "publish") if publish else item

    async def act(self, kind: str, item: dict[str, Any], action: str) -> dict[str, Any]:
        done = await self.move(kind, item, action)
        assert done.status_code == 200, done.text
        after: dict[str, Any] = done.json()
        return after

    async def move(self, kind: str, item: dict[str, Any], action: str) -> httpx.Response:
        return await self.call(
            "POST", f"{kind}/{item['id']}/{action}", {"version": item["version"]}
        )

    async def change(self, kind: str, item: dict[str, Any], **changes: Any) -> httpx.Response:
        """As the admin's form does it: every editable field of the item, with changes."""
        fields = [*await self.body_names(kind)]
        body = {name: item[name] for name in fields if name in item}
        body |= {"version": item["version"]} | changes
        return await self.call("PATCH", f"{kind}/{item['id']}", body)

    async def body_names(self, kind: str) -> list[str]:
        document = self.api.client._transport.app.openapi()  # type: ignore[attr-defined]
        operation = document["paths"][f"/api/v1/admin/{kind}"]["post"]
        ref = operation["requestBody"]["content"]["application/json"]["schema"]["$ref"]
        return list(document["components"]["schemas"][ref.rsplit("/", 1)[1]]["properties"])
