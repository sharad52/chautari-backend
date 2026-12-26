"""Reading the audit log (AU-05, AC-08, AC-10)."""

from datetime import timedelta
from typing import Any
from uuid import UUID

import httpx
import pytest

from app.core.bff import RequestMeta
from app.core.ids import new_id
from app.modules.audit.service import SYSTEM, Actor, AuditService, Change
from tests.integration.conftest import Api, EnrolledAdmin

LOGS = "/api/v1/admin/audit-logs"
MAYA = Actor("admin", UUID("0190a000-0000-7000-8000-000000000001"), "Maya Rai")
PAGE_ID = "0190a000-0000-7000-8000-0000000000aa"


async def record(api: Api, action: str, **overrides: Any) -> None:
    values: dict[str, Any] = {"actor": SYSTEM, "outcome": "success", "meta": None} | overrides
    async with api.db.sessionmaker() as session:
        await AuditService(session, api.clock).record(action=action, **values)
        await session.commit()


async def get(api: Api, admin: EnrolledAdmin, path: str = "", **params: Any) -> httpx.Response:
    # A parameter named `from` cannot be a keyword argument: `from_` stands for it.
    query = {name.rstrip("_"): value for name, value in params.items()}
    return await api.client.get(LOGS + path, params=query, headers=admin.auth)


async def actions(api: Api, admin: EnrolledAdmin, **params: Any) -> list[str]:
    """The listed actions, without those the fixture's own sign-in wrote."""
    response = await get(api, admin, **params)
    assert response.status_code == 200, response.text
    names = [item["action"] for item in response.json()["items"]]
    return [name for name in names if not name.startswith("admin.")]


async def test_list_returns_newest_first_with_the_contract_fields(
    api: Api, signed_in_admin: EnrolledAdmin
) -> None:
    await record(api, "page.create")
    api.clock.advance(seconds=1)
    await record(
        api,
        "page.update",
        actor=MAYA,
        entity=("page", PAGE_ID),
        changes=[Change("title", "Old", None), Change("contactEmail", "a", "b")],
        meta=RequestMeta("203.0.113.9", "Firefox/140", "req-1"),
    )
    body = (await get(api, signed_in_admin)).json()
    assert {key: body[key] for key in ("page", "pageSize", "totalPages")} == {
        "page": 1,
        "pageSize": 20,
        "totalPages": 1,
    }
    assert body["total"] == len(body["items"])
    newest = dict(body["items"][0])
    assert newest.pop("id")
    assert newest == {
        "at": "2027-03-01T06:00:31Z",
        "actor": {"type": "admin", "id": str(MAYA.id), "label": "Maya Rai"},
        "action": "page.update",
        "entityType": "page",
        "entityId": PAGE_ID,
        "changes": [
            {"path": "title", "from": "Old", "to": None},
            {"path": "contactEmail", "redacted": True},
        ],
        "ipPrefix": "203.0.113.0/24",
        "userAgent": "Firefox/140",
        "requestId": "req-1",
        "outcome": "success",
    }
    assert body["items"][1]["action"] == "page.create"


async def test_get_one_entry(api: Api, signed_in_admin: EnrolledAdmin) -> None:
    await record(api, "page.create")
    listed = (await get(api, signed_in_admin)).json()["items"][0]
    response = await get(api, signed_in_admin, f"/{listed['id']}")
    assert (response.status_code, response.json()) == (200, listed)


async def test_unknown_id_is_404_and_malformed_id_is_422(
    api: Api, signed_in_admin: EnrolledAdmin
) -> None:
    unknown = await get(api, signed_in_admin, f"/{new_id()}")
    assert (unknown.status_code, unknown.json()["code"]) == (404, "not_found")
    malformed = await get(api, signed_in_admin, "/not-an-id")
    assert (malformed.status_code, malformed.json()["code"]) == (422, "validation")


# Each finds the cancelled booking and not the updated page.
MATCHING: list[dict[str, str]] = [
    {"actorType": "visitor"},
    {"outcome": "failure"},
    {"entityType": "trek"},
    {"action": "booking."},
    {"from_": "2027-03-01T07:00:00Z"},
    {"from_": "2027-03-01T12:45:00+05:45"},
    {"q": "BOOKING.canc"},
    {"q": "TREK"},
    {"from_": "2027-03-01T07:00:00.000Z"},
    {"q": "hst-abc234"},
    {"q": "visitor"},
    {"q": "REQ-9"},
    {"actorType": "visitor", "outcome": "failure"},
]


async def test_each_filter(api: Api, signed_in_admin: EnrolledAdmin) -> None:
    await record(api, "page.update", actor=MAYA, entity=("page", PAGE_ID))
    api.clock.advance(hours=2)
    await record(
        api,
        "booking.cancel",
        actor=Actor("visitor", new_id(), "Visitor"),
        entity=("trek", "HST-ABC234"),
        outcome="failure",
        meta=RequestMeta("203.0.113.9", None, "req-9"),
    )
    api.clock.advance(hours=-2)  # the fixture's access token is short-lived
    found = {str(params): await actions(api, signed_in_admin, **params) for params in MATCHING}
    assert found == {str(params): ["booking.cancel"] for params in MATCHING}


async def test_filters_are_combined(api: Api, signed_in_admin: EnrolledAdmin) -> None:
    await record(api, "page.update", entity=("page", PAGE_ID))
    await record(api, "page.update", entity=("page", PAGE_ID), outcome="failure")
    assert await actions(api, signed_in_admin, entityType="page", outcome="failure") == [
        "page.update"
    ]
    assert await actions(api, signed_in_admin, entityType="faq", outcome="failure") == []


async def test_search_does_not_look_into_changes(api: Api, signed_in_admin: EnrolledAdmin) -> None:
    await record(api, "page.update", changes=[Change("title", "Everest", "Annapurna")])
    assert await actions(api, signed_in_admin, q="everest") == []


async def test_wildcards_in_filters_are_ordinary_characters(
    api: Api, signed_in_admin: EnrolledAdmin
) -> None:
    await record(api, "page.update", entity=("page", "plain"))
    await record(api, "sale_100%.set", entity=("page", "back\\slash"))
    assert await actions(api, signed_in_admin, q="%") == ["sale_100%.set"]
    assert await actions(api, signed_in_admin, q="_") == ["sale_100%.set"]
    assert await actions(api, signed_in_admin, q="\\") == ["sale_100%.set"]
    assert await actions(api, signed_in_admin, action="sale_") == ["sale_100%.set"]
    assert await actions(api, signed_in_admin, action="page_") == []
    assert await actions(api, signed_in_admin, action="%") == []


async def test_from_is_included_and_to_is_not(api: Api, signed_in_admin: EnrolledAdmin) -> None:
    await record(api, "page.first")
    start = api.clock.now()
    api.clock.advance(minutes=1)
    await record(api, "page.second")
    window = {"from_": start.isoformat(), "to": (start + timedelta(minutes=1)).isoformat()}
    assert await actions(api, signed_in_admin, **window) == ["page.first"]


async def test_pages_do_not_overlap_when_times_are_equal(
    api: Api, signed_in_admin: EnrolledAdmin
) -> None:
    for n in range(5):
        await record(api, f"page.{n}")
    seen = []
    for page in (1, 2, 3):
        response = await get(api, signed_in_admin, action="page.", page=page, pageSize=2)
        seen += [item["action"] for item in response.json()["items"]]
        assert (response.json()["total"], response.json()["totalPages"]) == (5, 3)
    assert seen == ["page.4", "page.3", "page.2", "page.1", "page.0"]


async def test_page_past_the_end_is_empty_with_the_total(
    api: Api, signed_in_admin: EnrolledAdmin
) -> None:
    await record(api, "page.create")
    for page in (9, 10**12):
        response = await get(api, signed_in_admin, action="page.", page=page)
        assert response.status_code == 200, response.text
        assert response.json() == {
            "items": [],
            "page": page,
            "pageSize": 20,
            "total": 1,
            "totalPages": 1,
        }
    nothing = (await get(api, signed_in_admin, action="faq.")).json()
    assert (nothing["total"], nothing["totalPages"]) == (0, 0)


BAD_PARAMETERS: list[dict[str, Any]] = [
    {"pageSize": 101},
    {"pageSize": 0},
    {"page": 0},
    {"page": "x"},
    {"sort": "at"},
    {"actorType": "root"},
    {"outcome": "maybe"},
    {"q": ""},
    {"q": "x" * 101},
    {"q": "a\x00b"},
    {"action": "x" * 61},
    {"entityType": "x" * 41},
    {"from_": "2027-03-01T00:00:00"},
    {"to": "yesterday"},
    {"from_": "2027"},  # not a year to us, and not seconds since 1970 either
    {"to": "2027"},
    {"from_": "-1"},
    {"from_": "1700000000.5"},
    {"from_": "0001-01-01T00:00:00+14:00"},  # outside the calendar once in UTC
    {"to": "9999-12-31T23:59:59-14:00"},
    {"outcom": "failure"},
]


async def test_bad_parameters_are_422(api: Api, signed_in_admin: EnrolledAdmin) -> None:
    for params in BAD_PARAMETERS:
        response = await get(api, signed_in_admin, **params)
        assert (response.status_code, response.json()["code"]) == (422, "validation"), params
        assert response.json()["fields"][0]["path"] == next(iter(params)).rstrip("_"), params


async def test_the_sort_the_contract_allows_is_accepted(
    api: Api, signed_in_admin: EnrolledAdmin
) -> None:
    assert (await get(api, signed_in_admin, sort="-at")).status_code == 200


@pytest.mark.parametrize("method", ["POST", "PUT", "PATCH", "DELETE"])
async def test_there_is_no_way_to_write_through_the_api(
    api: Api, signed_in_admin: EnrolledAdmin, method: str
) -> None:
    for path in (LOGS, f"{LOGS}/{new_id()}"):
        response = await api.client.request(method, path, json={}, headers=signed_in_admin.auth)
        assert (response.status_code, response.json()["code"]) == (405, "not_found")
