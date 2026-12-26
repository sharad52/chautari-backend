"""Superadmin sessions and re-authentication (SS-03..SS-09, SS-11, SA-08)."""

import asyncio
import json
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from fastapi.routing import iter_route_contexts
from sqlalchemy import text

from app.core import totp
from app.core.access import Access, route_access
from app.main import API_PREFIX, create_app
from app.modules.admins.sessions import RecentReauthDep
from tests.helpers import bff_headers, running_client
from tests.integration.conftest import (
    ADMIN_EMAIL,
    ADMIN_PASSWORD,
    Api,
    EnrolledAdmin,
    VerifiedVisitor,
    admin_challenge,
)

AUTH = "/api/v1/admin/auth"


async def me(api: Api, access_token: str) -> httpx.Response:
    headers = {"Authorization": f"Bearer {access_token}"}
    return await api.client.get(f"{AUTH}/me", headers=headers)


async def refresh(api: Api, refresh_token: str) -> httpx.Response:
    return await api.client.post(f"{AUTH}/refresh", json={"refreshToken": refresh_token})


async def logout(api: Api, refresh_token: str) -> httpx.Response:
    return await api.client.post(f"{AUTH}/logout", json={"refreshToken": refresh_token})


async def reauth(api: Api, access_token: str, **body: str) -> httpx.Response:
    headers = {"Authorization": f"Bearer {access_token}"}
    return await api.client.post(f"{AUTH}/reauth", json=body, headers=headers)


async def second_session(api: Api, admin: EnrolledAdmin) -> dict[str, Any]:
    body = {"mfaToken": await admin_challenge(api), "code": admin.code(api)}
    response = await api.client.post(f"{AUTH}/mfa/verify", json=body)
    assert response.status_code == 200, response.text
    data: dict[str, Any] = response.json()
    return data


async def last_audit(api: Api) -> tuple[str, str]:
    query = "SELECT action, outcome FROM audit_logs ORDER BY id DESC LIMIT 1"
    async with api.db.engine.connect() as conn:
        action, outcome = (await conn.execute(text(query))).one()
    return action, outcome


def refused(response: httpx.Response) -> tuple[int, str]:
    return response.status_code, response.json()["code"]


async def test_visitor_token_is_403_and_no_token_401_on_every_admin_route(
    api: Api, verified_visitor: VerifiedVisitor
) -> None:
    checked = 0
    for route in iter_route_contexts(create_app(api.settings).routes):
        in_api = (route.path or "").startswith(API_PREFIX + "/")
        if not in_api or route_access(route) != {Access.SUPERADMIN}:
            continue
        path = (route.path or "").replace("{", "").replace("}", "")
        for method in route.methods or ():
            checked += 1
            call = api.client.request
            as_visitor = await call(method, path, json={}, headers=verified_visitor.auth)
            assert refused(as_visitor) == (403, "forbidden"), path
            assert refused(await call(method, path, json={})) == (401, "unauthorized"), path
    assert checked >= 2


@pytest.mark.parametrize("prefix", ["hst_aa_", "hst_ar_", "hst_am_", ""])
async def test_unknown_token_is_401(api: Api, prefix: str) -> None:
    assert refused(await me(api, prefix + "x" * 43)) == (401, "unauthorized")


async def test_admin_token_is_403_for_a_visitor_route(
    api: Api, enrolled_admin: EnrolledAdmin
) -> None:
    response = await api.client.get("/api/v1/auth/me", headers=enrolled_admin.auth)
    assert refused(response) == (403, "forbidden")


async def test_me_returns_the_contract_fields(api: Api, enrolled_admin: EnrolledAdmin) -> None:
    response = await me(api, enrolled_admin.access_token)
    assert response.status_code == 200, response.text
    assert response.json() == {
        "id": enrolled_admin.id,
        "email": ADMIN_EMAIL,
        "name": "Maya Rai",
        "role": "superadmin",
        "status": "active",
        "mfaEnrolled": True,
        "lastLoginAt": "2027-03-01T06:00:00Z",
        "idleExpiresAt": "2027-03-01T06:15:30Z",
        "absoluteExpiresAt": "2027-03-01T14:00:00Z",
        "reauthUntil": None,
        "recoveryCodesLeft": 10,
    }
    body = {
        "mfaToken": await admin_challenge(api),
        "recoveryCode": enrolled_admin.recovery_codes[0],
    }
    assert (await api.client.post(f"{AUTH}/mfa/verify", json=body)).status_code == 200
    assert (await me(api, enrolled_admin.access_token)).json()["recoveryCodesLeft"] == 9


async def test_access_token_lasts_5_minutes(api: Api, enrolled_admin: EnrolledAdmin) -> None:
    api.clock.advance(minutes=4, seconds=29)
    assert (await me(api, enrolled_admin.access_token)).status_code == 200
    api.clock.advance(seconds=1)
    assert refused(await me(api, enrolled_admin.access_token)) == (401, "session_expired")
    assert (await refresh(api, enrolled_admin.refresh_token)).status_code == 200


async def test_idle_15_minutes_ends_the_session(api: Api, enrolled_admin: EnrolledAdmin) -> None:
    assert (await me(api, enrolled_admin.access_token)).status_code == 200
    api.clock.advance(minutes=15)
    late = await refresh(api, enrolled_admin.refresh_token)
    assert refused(late) == (401, "session_expired")


async def test_refreshing_alone_does_not_count_as_activity(
    api: Api, enrolled_admin: EnrolledAdmin
) -> None:
    """A forgotten tab that only refreshes is signed out all the same."""
    pair = {"refreshToken": enrolled_admin.refresh_token}
    for _ in range(3):
        api.clock.advance(minutes=4)
        pair = (await refresh(api, pair["refreshToken"])).json()
    api.clock.advance(minutes=3)  # the last access token is still fresh, the session is not
    assert refused(await me(api, pair["accessToken"])) == (401, "session_expired")
    assert refused(await refresh(api, pair["refreshToken"])) == (401, "session_expired")


async def test_activity_extends_idle_but_never_past_8_hours(
    api: Api, enrolled_admin: EnrolledAdmin
) -> None:
    pair = {"refreshToken": enrolled_admin.refresh_token}
    idle_until = ""
    for _ in range(47):  # 7 hours and 50 minutes, a request every 10 minutes
        api.clock.advance(minutes=10)
        pair = (await refresh(api, pair["refreshToken"])).json()
        current = await me(api, pair["accessToken"])
        assert current.status_code == 200
        idle_until = current.json()["idleExpiresAt"]
    assert idle_until == "2027-03-01T14:00:00Z"
    api.clock.advance(minutes=10)
    assert refused(await refresh(api, pair["refreshToken"])) == (401, "session_expired")
    assert refused(await me(api, pair["accessToken"])) == (401, "session_expired")


async def test_refresh_rotates_and_retry_within_30_seconds_returns_the_same_pair(
    api: Api, enrolled_admin: EnrolledAdmin
) -> None:
    first, second = await asyncio.gather(
        refresh(api, enrolled_admin.refresh_token), refresh(api, enrolled_admin.refresh_token)
    )
    assert (first.status_code, second.status_code) == (200, 200)
    assert first.json() == second.json()
    assert set(first.json()) == {
        "accessToken",
        "accessTokenExpiresAt",
        "refreshToken",
        "refreshTokenExpiresAt",
    }
    assert first.json()["accessToken"].startswith("hst_aa_")
    assert first.json()["refreshToken"] != enrolled_admin.refresh_token
    api.clock.advance(seconds=30)
    assert (await refresh(api, enrolled_admin.refresh_token)).json() == first.json()


async def test_reuse_after_30_seconds_ends_the_session_and_is_audited(
    api: Api, enrolled_admin: EnrolledAdmin
) -> None:
    pair = (await refresh(api, enrolled_admin.refresh_token)).json()
    api.clock.advance(seconds=31)
    assert refused(await refresh(api, enrolled_admin.refresh_token)) == (401, "session_expired")
    assert await last_audit(api) == ("admin.session.refresh_reuse", "failure")
    assert refused(await me(api, pair["accessToken"])) == (401, "session_expired")
    assert refused(await refresh(api, pair["refreshToken"])) == (401, "session_expired")


@pytest.mark.parametrize("prefix", ["hst_ar_", "hst_vr_"])
async def test_unknown_refresh_token_is_401(api: Api, prefix: str) -> None:
    assert refused(await refresh(api, prefix + "x" * 43)) == (401, "unauthorized")
    assert refused(await logout(api, prefix + "x" * 43)) == (401, "unauthorized")


async def test_visitor_refresh_token_is_refused(
    api: Api, verified_visitor: VerifiedVisitor
) -> None:
    assert refused(await refresh(api, verified_visitor.refresh_token)) == (401, "unauthorized")


async def test_logout_works_without_an_access_token(
    api: Api, enrolled_admin: EnrolledAdmin
) -> None:
    other = await second_session(api, enrolled_admin)
    assert (await logout(api, enrolled_admin.refresh_token)).status_code == 204
    assert await last_audit(api) == ("admin.logout", "success")
    assert refused(await me(api, enrolled_admin.access_token)) == (401, "session_expired")
    assert (await me(api, other["accessToken"])).status_code == 200
    assert (await logout(api, enrolled_admin.refresh_token)).status_code == 204


async def test_disabled_admin_is_signed_out_at_once(
    api: Api, enrolled_admin: EnrolledAdmin
) -> None:
    async with api.db.engine.begin() as conn:
        await conn.execute(text("UPDATE admin_users SET status = 'disabled'"))
    assert refused(await me(api, enrolled_admin.access_token)) == (401, "session_expired")
    assert refused(await refresh(api, enrolled_admin.refresh_token)) == (401, "session_expired")


def app_with_a_protected_route(api: Api) -> FastAPI:
    app = create_app(api.settings, services=api.services)

    async def protected(current: RecentReauthDep) -> dict[str, str]:
        return {"admin": str(current.admin.id)}

    app.add_api_route("/api/v1/test-only", protected, methods=["DELETE"])
    return app


@pytest.mark.parametrize("proof", ["password", "code"])
async def test_reauth_lasts_5_minutes_on_this_session_only(
    api: Api, enrolled_admin: EnrolledAdmin, proof: str
) -> None:
    other = await second_session(api, enrolled_admin)
    api.clock.advance(seconds=30)
    async with running_client(app_with_a_protected_route(api)) as client:
        client.headers.update(bff_headers(api.settings))

        async def delete(token: str) -> httpx.Response:
            headers = {"Authorization": f"Bearer {token}"}
            return await client.delete("/api/v1/test-only", headers=headers)

        token = enrolled_admin.access_token
        assert refused(await delete(token)) == (403, "reauth_required")
        value = ADMIN_PASSWORD if proof == "password" else enrolled_admin.code(api)
        confirmed = await reauth(api, token, **{proof: value})
        assert confirmed.status_code == 200, confirmed.text
        assert confirmed.json() == {"reauthUntil": "2027-03-01T06:06:00Z"}
        assert await last_audit(api) == ("admin.reauth", "success")
        assert (await delete(token)).status_code == 200
        assert refused(await delete(other["accessToken"])) == (403, "reauth_required")
        shown = (await me(api, token)).json()
        assert shown["reauthUntil"] == "2027-03-01T06:06:00Z"

        api.clock.advance(minutes=3)
        pair = (await refresh(api, enrolled_admin.refresh_token)).json()
        assert (await delete(pair["accessToken"])).status_code == 200
        api.clock.advance(minutes=2)
        assert refused(await delete(pair["accessToken"])) == (403, "reauth_required")
        assert (await me(api, pair["accessToken"])).json()["reauthUntil"] is None


async def test_code_from_login_cannot_reauth(api: Api, enrolled_admin: EnrolledAdmin) -> None:
    code = enrolled_admin.code(api)
    session = await second_session(api, enrolled_admin)
    replayed = await reauth(api, session["accessToken"], code=code)
    assert refused(replayed) == (401, "invalid_mfa_code")
    api.clock.advance(seconds=30)
    fresh = enrolled_admin.code(api)
    assert (await reauth(api, session["accessToken"], code=fresh)).status_code == 200


async def test_wrong_reauth_is_audited_and_limited(api: Api, enrolled_admin: EnrolledAdmin) -> None:
    token = enrolled_admin.access_token
    wrong_password = await reauth(api, token, password="not the right one")
    assert refused(wrong_password) == (401, "invalid_credentials")
    assert await last_audit(api) == ("admin.reauth", "failure")
    step = int(api.clock.now().timestamp()) // totp.STEP_SECONDS
    old_code = totp.code_at(enrolled_admin.secret, step - 50)
    assert refused(await reauth(api, token, code=old_code)) == (401, "invalid_mfa_code")
    assert (await reauth(api, token, password="still wrong")).status_code == 401
    limited = await reauth(api, token, password=ADMIN_PASSWORD)
    assert refused(limited) == (429, "rate_limited")
    assert (await me(api, token)).json()["reauthUntil"] is None


@pytest.mark.parametrize("body", [{}, {"password": "x", "code": "123456"}, {"code": "12"}])
async def test_exactly_one_of_password_and_code(
    api: Api, enrolled_admin: EnrolledAdmin, body: dict[str, str]
) -> None:
    response = await reauth(api, enrolled_admin.access_token, **body)
    assert refused(response) == (422, "validation")


@pytest.mark.parametrize("area", ["/api/v1/auth", AUTH])
@pytest.mark.parametrize(
    "token",
    ["", "revoked-refresh-token", "x" * 600]
    + [
        prefix + rest
        for prefix in ("hst_vr_", "hst_ar_")
        for rest in ("", "\x00", "नमस्ते", "\ud800", "x" * 5000)
    ],
    ids=ascii,
)
async def test_a_refresh_token_of_any_shape_gives_401(api: Api, area: str, token: str) -> None:
    """A damaged or old cookie must lead to the login page. The frontend knows only a 401 as
    "signed out"; anything else is an error page that comes back until the cookie is gone."""
    for path in ("refresh", "logout"):
        # Written out here: httpx itself cannot send half a surrogate pair.
        body = json.dumps({"refreshToken": token})
        headers = {"Content-Type": "application/json"}
        answer = await api.client.post(f"{area}/{path}", content=body, headers=headers)
        assert refused(answer) == (401, "unauthorized")
