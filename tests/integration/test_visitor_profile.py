"""Read, update and delete the visitor's own account (VA-09, VA-10, AC-02, AC-03)."""

import asyncio
from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import text

from app.modules.visitors.repository import VisitorRepository
from tests.integration.conftest import (
    VISITOR_PASSWORD,
    Api,
    VerifiedVisitor,
    make_verified_visitor,
)

ME = "/api/v1/auth/me"
EMAIL = "asha@example.com"
PROFILE = {"fullName": "Asha Gurung", "phone": "+9779811111111", "country": "IN"}


async def me(api: Api, visitor: VerifiedVisitor) -> httpx.Response:
    return await api.client.get(ME, headers=visitor.auth)


async def update(api: Api, visitor: VerifiedVisitor, body: dict[str, Any]) -> httpx.Response:
    return await api.client.patch(ME, json=body, headers=visitor.auth)


async def delete(
    api: Api, visitor: VerifiedVisitor, password: str = VISITOR_PASSWORD
) -> httpx.Response:
    return await api.client.request("DELETE", ME, json={"password": password}, headers=visitor.auth)


async def rows(api: Api, query: str) -> list[Any]:
    async with api.db.engine.connect() as conn:
        return list((await conn.execute(text(query))).mappings())


def assert_code(response: httpx.Response, status: int, code: str) -> None:
    assert response.status_code == status, response.text
    assert response.json()["code"] == code


# Read


async def test_me_returns_exactly_the_contract_fields(
    api: Api, verified_visitor: VerifiedVisitor
) -> None:
    response = await me(api, verified_visitor)
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {
        "id",
        "email",
        "fullName",
        "phone",
        "country",
        "emailVerifiedAt",
        "status",
        "createdAt",
        "lastLoginAt",
    }
    assert body["id"] == verified_visitor.id
    assert body["email"] == EMAIL
    assert body["fullName"] == "Asha Karki"
    assert body["status"] == "active"


@pytest.mark.parametrize("method", ["GET", "PATCH", "DELETE"])
async def test_me_without_a_token_is_401(api: Api, method: str) -> None:
    assert_code(await api.client.request(method, ME), 401, "unauthorized")


async def test_disabled_visitor_gets_401(api: Api, verified_visitor: VerifiedVisitor) -> None:
    await api.set_status(verified_visitor.id, "disabled")
    assert_code(await me(api, verified_visitor), 401, "session_expired")
    assert_code(await update(api, verified_visitor, PROFILE), 401, "session_expired")


# Update


async def test_update_changes_name_phone_and_country(
    api: Api, verified_visitor: VerifiedVisitor
) -> None:
    before = (await me(api, verified_visitor)).json()
    response = await update(api, verified_visitor, PROFILE)
    assert response.status_code == 200
    assert response.json() == before | PROFILE
    assert (await me(api, verified_visitor)).json() == before | PROFILE


async def test_update_reaches_only_the_signed_in_visitor(
    api: Api, verified_visitor: VerifiedVisitor
) -> None:
    other = await make_verified_visitor(api, "bina@example.com")
    before = (await me(api, other)).json()
    assert (await update(api, verified_visitor, PROFILE)).status_code == 200
    assert (await me(api, other)).json() == before


@pytest.mark.parametrize(
    "extra", ["email", "status", "role", "emailVerifiedAt", "id", "termsVersion", "full_name"]
)
async def test_update_refuses_other_fields(
    api: Api, verified_visitor: VerifiedVisitor, extra: str
) -> None:
    before = (await me(api, verified_visitor)).json()
    response = await update(api, verified_visitor, {**PROFILE, extra: "x"})
    assert_code(response, 422, "validation")
    assert [(e["path"], e["code"]) for e in response.json()["fields"]] == [
        (extra, "extra_forbidden")
    ]
    assert (await me(api, verified_visitor)).json() == before


async def test_name_of_only_spaces_is_422(api: Api, verified_visitor: VerifiedVisitor) -> None:
    blank = await update(api, verified_visitor, {**PROFILE, "fullName": "     "})
    assert_code(blank, 422, "validation")
    signup = await api.client.post(
        "/api/v1/auth/signup",
        json={
            **PROFILE,
            "fullName": "     ",
            "email": "new@example.com",
            "password": VISITOR_PASSWORD,
            "acceptTerms": True,
            "termsVersion": "2026-12",
        },
    )
    assert_code(signup, 422, "validation")


async def test_name_is_stored_without_outer_spaces(
    api: Api, verified_visitor: VerifiedVisitor
) -> None:
    response = await update(api, verified_visitor, {**PROFILE, "fullName": "  Asha Gurung "})
    assert response.json()["fullName"] == "Asha Gurung"


async def test_update_overlapping_a_delete_does_not_bring_details_back(
    api: Api, verified_visitor: VerifiedVisitor
) -> None:
    """The update is already past the token check when the account is deleted."""
    async with api.db.sessionmaker() as session:
        repo = VisitorRepository(session)
        await repo.by_id(UUID(verified_visitor.id), for_update=True)
        updating = asyncio.create_task(update(api, verified_visitor, PROFILE))
        await asyncio.sleep(0.3)
        assert not updating.done()
        await repo.anonymise(UUID(verified_visitor.id), api.clock.now())
        await session.commit()
    assert_code(await updating, 401, "session_expired")
    (row,) = await rows(api, "SELECT full_name, phone FROM visitors")
    assert dict(row) == {"full_name": "Deleted visitor", "phone": None}


# Delete


async def test_delete_with_wrong_password_is_401_and_changes_nothing(
    api: Api, verified_visitor: VerifiedVisitor
) -> None:
    before = (await me(api, verified_visitor)).json()
    assert_code(await delete(api, verified_visitor, "wrong"), 401, "invalid_credentials")
    assert (await me(api, verified_visitor)).json() == before


async def test_delete_password_guesses_are_limited(
    api: Api, verified_visitor: VerifiedVisitor
) -> None:
    codes = [(await delete(api, verified_visitor, "wrong")).status_code for _ in range(12)]
    assert codes[0] == 401
    assert codes[-1] == 429
    assert (await delete(api, verified_visitor)).status_code == 429


async def test_parallel_password_guesses_get_no_extra_tries(
    api: Api, verified_visitor: VerifiedVisitor
) -> None:
    responses = await asyncio.gather(*(delete(api, verified_visitor, "wrong") for _ in range(30)))
    codes = [response.status_code for response in responses]
    assert (codes.count(401), codes.count(429)) == (3, 27)


async def test_delete_anonymises_and_signs_out_everywhere(
    api: Api, verified_visitor: VerifiedVisitor
) -> None:
    credentials = {"email": EMAIL, "password": VISITOR_PASSWORD}
    second = (await api.client.post("/api/v1/auth/login", json=credentials)).json()

    done = await delete(api, verified_visitor)
    assert done.status_code == 204
    assert done.content == b""

    (row,) = await rows(api, "SELECT * FROM visitors")
    assert row["email"] == f"deleted-{verified_visitor.id}@deleted.invalid"
    assert row["full_name"] == "Deleted visitor"
    assert row["phone"] is None
    assert row["password_hash"] is None
    assert row["status"] == "disabled"
    assert row["deleted_at"] == api.clock.now()
    assert await rows(api, "SELECT id FROM visitor_action_tokens") == []
    assert await rows(api, "SELECT id FROM visitor_sessions WHERE revoked_at IS NULL") == []

    assert_code(await me(api, verified_visitor), 401, "session_expired")
    for token in (verified_visitor.refresh_token, second["refreshToken"]):
        gone = await api.client.post("/api/v1/auth/refresh", json={"refreshToken": token})
        assert_code(gone, 401, "session_expired")
    login = await api.client.post("/api/v1/auth/login", json=credentials)
    assert_code(login, 401, "invalid_credentials")


async def test_delete_leaves_other_visitors_alone(
    api: Api, verified_visitor: VerifiedVisitor
) -> None:
    other = await make_verified_visitor(api, "bina@example.com")
    forgot = {"email": other.email}
    await api.client.post("/api/v1/auth/forgot-password", json=forgot)
    assert (await delete(api, verified_visitor)).status_code == 204
    assert (await me(api, other)).status_code == 200
    assert [m.to for m in await api.deliver()] == [other.email]


@pytest.mark.parametrize("delivered", [True, False])
async def test_old_email_is_nowhere_after_delete(
    api: Api, verified_visitor: VerifiedVisitor, delivered: bool
) -> None:
    forgot = await api.client.post("/api/v1/auth/forgot-password", json={"email": EMAIL})
    assert forgot.status_code == 202
    if delivered:
        assert len(await api.deliver()) == 1
    assert (await delete(api, verified_visitor)).status_code == 204
    names = await rows(
        api,
        "SELECT table_name FROM information_schema.tables WHERE table_schema = current_schema()",
    )
    assert {"visitors", "outbox_messages"} <= {n["table_name"] for n in names}
    for name in names:
        table = name["table_name"]
        found = await rows(
            api,
            f"SELECT 1 FROM \"{table}\" t WHERE t::text LIKE '%{EMAIL}%'",  # noqa: S608
        )
        assert found == [], table
    assert await api.deliver() == []


async def test_deleted_email_can_sign_up_again(api: Api, verified_visitor: VerifiedVisitor) -> None:
    assert (await delete(api, verified_visitor)).status_code == 204
    again = await make_verified_visitor(api)
    assert again.id != verified_visitor.id
    assert (await me(api, again)).json()["email"] == EMAIL
