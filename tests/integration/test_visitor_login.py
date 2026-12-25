"""Login, refresh, logout and logout-all through the HTTP API (VA-04, VA-11, RL-01,
RL-02, RL-06, RL-07, SS-09)."""

from typing import Any

import pytest
from sqlalchemy import text

from app.core.passwords import PasswordHasher
from app.main import create_app
from tests.helpers import UNREACHABLE_REDIS_URL, bff_headers, running_client
from tests.integration.conftest import (
    VISITOR_PASSWORD,
    Api,
    VerifiedVisitor,
    make_verified_visitor,
)

LOGIN = "/api/v1/auth/login"
REFRESH = "/api/v1/auth/refresh"
LOGOUT = "/api/v1/auth/logout"
LOGOUT_ALL = "/api/v1/auth/logout-all"


def creds(email: str = "asha@example.com", password: str = VISITOR_PASSWORD) -> dict[str, str]:
    return {"email": email, "password": password}


def without_request_id(body: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in body.items() if k != "requestId"}


async def test_login_success_returns_session(api: Api, verified_visitor: VerifiedVisitor) -> None:
    api.clock.advance(hours=1)
    response = await api.client.post(LOGIN, json=creds(email=" ASHA@example.com "))
    assert response.status_code == 200
    body = response.json()
    assert body["accessToken"].startswith("hst_va_")
    assert body["refreshToken"].startswith("hst_vr_")
    assert body["visitor"]["id"] == verified_visitor.id
    assert body["visitor"]["lastLoginAt"] == "2027-03-01T07:00:00Z"


async def test_wrong_password_unknown_email_unverified_disabled_all_identical(
    api: Api, verified_visitor: VerifiedVisitor
) -> None:
    await api.client.post(
        "/api/v1/auth/signup",
        json={
            "fullName": "Bina Rai",
            "email": "bina@example.com",
            "phone": "+9779800000001",
            "country": "NP",
            "password": VISITOR_PASSWORD,
            "acceptTerms": True,
            "termsVersion": "2026-12",
        },
    )
    await api.deliver()  # Bina never follows her link
    await make_verified_visitor(api, email="chandra@example.com")
    async with api.db.engine.begin() as conn:
        await conn.execute(
            text("UPDATE visitors SET status = 'disabled' WHERE email = 'chandra@example.com'")
        )

    attempts = [
        creds(password="wrong password here"),  # wrong password
        creds(email="nobody@example.com"),  # unknown email
        creds(email="bina@example.com"),  # right password, not verified
        creds(email="chandra@example.com"),  # right password, disabled
    ]
    responses = [await api.client.post(LOGIN, json=a) for a in attempts]
    assert {r.status_code for r in responses} == {401}
    bodies = [without_request_id(r.json()) for r in responses]
    assert bodies[0]["code"] == "invalid_credentials"
    assert all(b == bodies[0] for b in bodies)


async def test_unknown_email_still_runs_argon2(api: Api, monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str | None] = []
    original = PasswordHasher.verify

    async def spy(self: PasswordHasher, stored: str | None, password: str) -> bool:
        calls.append(stored)
        return await original(self, stored, password)

    monkeypatch.setattr(PasswordHasher, "verify", spy)
    response = await api.client.post(LOGIN, json=creds(email="nobody@example.com"))
    assert response.status_code == 401
    assert calls == [None]


async def test_progressive_delay_then_429(api: Api, verified_visitor: VerifiedVisitor) -> None:
    wrong = creds(password="wrong password here")
    for _ in range(3):
        assert (await api.client.post(LOGIN, json=wrong)).status_code == 401
    blocked = await api.client.post(LOGIN, json=creds())  # even the right password waits
    assert blocked.status_code == 429
    assert blocked.json()["code"] == "rate_limited"
    assert blocked.headers["Retry-After"] == "2"


async def test_failures_from_other_ip_do_not_block_owner(
    api: Api, verified_visitor: VerifiedVisitor
) -> None:
    attacker = {"X-Client-IP": "198.51.100.66"}
    for _ in range(5):
        await api.client.post(LOGIN, json=creds(password="wrong password here"), headers=attacker)
    assert (await api.client.post(LOGIN, json=creds(), headers=attacker)).status_code == 429
    assert (await api.client.post(LOGIN, json=creds())).status_code == 200


async def test_login_ip_limit_20_per_15_min(api: Api) -> None:
    for n in range(20):
        response = await api.client.post(LOGIN, json=creds(email=f"v{n}@example.com"))
        assert response.status_code == 401
    limited = await api.client.post(LOGIN, json=creds(email="v20@example.com"))
    assert limited.status_code == 429
    assert int(limited.headers["Retry-After"]) > 0


async def test_login_network_limit_100_per_hour(api: Api) -> None:
    # Five addresses in one /24, twenty attempts each: the 101st from the network is refused.
    for host in range(5):
        headers = {"X-Client-IP": f"203.0.113.{host + 1}"}
        for n in range(20):
            email = f"h{host}n{n}@example.com"
            response = await api.client.post(LOGIN, json=creds(email=email), headers=headers)
            assert response.status_code == 401
    other = {"X-Client-IP": "203.0.113.200"}
    limited = await api.client.post(LOGIN, json=creds(email="x@example.com"), headers=other)
    assert limited.status_code == 429


async def test_login_and_signup_work_with_redis_down(
    api: Api, verified_visitor: VerifiedVisitor
) -> None:
    settings = api.settings.model_copy(update={"redis_url": UNREACHABLE_REDIS_URL})
    app = create_app(settings, services=api.services)
    async with running_client(app) as client:
        client.headers.update(bff_headers(settings))
        assert (await client.post(LOGIN, json=creds())).status_code == 200
        signup = await client.post(
            "/api/v1/auth/signup",
            json={
                "fullName": "Dipa Tamang",
                "email": "dipa@example.com",
                "phone": "+9779800000002",
                "country": "NP",
                "password": VISITOR_PASSWORD,
                "acceptTerms": True,
                "termsVersion": "2026-12",
            },
        )
        assert signup.status_code == 202
    # The verification email still goes out: the outbox is in PostgreSQL.
    assert [m.to for m in await api.deliver()] == ["dipa@example.com"]


async def test_new_device_email_on_second_device_only(
    api: Api, verified_visitor: VerifiedVisitor
) -> None:
    same = {
        "User-Agent": "node",  # what the Next.js server itself sends
        "X-Client-User-Agent": "Firefox/140",
        "X-Client-IP": "203.0.113.9",
    }
    # The verify-email sign-in used the test client's default device.
    first = await api.client.post(LOGIN, json=creds(), headers=same)
    assert first.status_code == 200
    (message,) = await api.deliver()
    assert message.to == verified_visitor.email
    assert "new" in message.subject.lower()
    assert "Firefox/140" in message.text
    assert "203.0.113.0/24" in message.text
    assert "203.0.113.9" not in message.text
    assert "node" not in message.text
    # A page the frontend has: resetting the password signs out every device.
    assert "http://localhost:3000/forgot-password" in message.text
    assert "/account/security" not in message.text

    again = await api.client.post(
        LOGIN, json=creds(), headers={**same, "X-Client-IP": "203.0.113.77"}
    )
    assert again.status_code == 200
    assert await api.deliver() == []


async def test_first_sign_in_sends_no_new_device_email(api: Api) -> None:
    await make_verified_visitor(api)
    assert await api.deliver() == []


async def test_refresh_endpoint_rotates(api: Api, verified_visitor: VerifiedVisitor) -> None:
    response = await api.client.post(REFRESH, json={"refreshToken": verified_visitor.refresh_token})
    assert response.status_code == 200
    body = response.json()
    assert set(body) == {
        "accessToken",
        "accessTokenExpiresAt",
        "refreshToken",
        "refreshTokenExpiresAt",
    }
    assert body["refreshToken"] != verified_visitor.refresh_token
    new_auth = {"Authorization": f"Bearer {body['accessToken']}"}
    assert (await api.client.post(LOGOUT_ALL, headers=new_auth)).status_code == 204

    bad = await api.client.post(REFRESH, json={"refreshToken": "hst_vr_" + "A" * 43})
    assert bad.status_code == 401
    assert bad.json()["code"] == "unauthorized"


async def test_refresh_limit_60_per_ip_per_minute(
    api: Api, verified_visitor: VerifiedVisitor
) -> None:
    junk = {"refreshToken": "hst_vr_" + "A" * 43}
    for _ in range(60):
        assert (await api.client.post(REFRESH, json=junk)).status_code == 401
    assert (await api.client.post(REFRESH, json=junk)).status_code == 429


async def test_logout_revokes_family_and_logout_all_revokes_every_session(
    api: Api, verified_visitor: VerifiedVisitor
) -> None:
    other = (await api.client.post(LOGIN, json=creds())).json()
    other_auth = {"Authorization": f"Bearer {other['accessToken']}"}

    out = await api.client.post(LOGOUT, json={"refreshToken": verified_visitor.refresh_token})
    assert out.status_code == 204
    assert out.content == b""
    gone = await api.client.post(LOGOUT_ALL, headers=verified_visitor.auth)
    assert gone.status_code == 401
    assert gone.json()["code"] == "session_expired"
    refreshed = await api.client.post(
        REFRESH, json={"refreshToken": verified_visitor.refresh_token}
    )
    assert refreshed.status_code == 401

    third = (await api.client.post(LOGIN, json=creds())).json()
    assert (await api.client.post(LOGOUT_ALL, headers=other_auth)).status_code == 204
    for token in (other["accessToken"], third["accessToken"]):
        response = await api.client.post(LOGOUT_ALL, headers={"Authorization": f"Bearer {token}"})
        assert response.status_code == 401
    assert (
        await api.client.post(REFRESH, json={"refreshToken": third["refreshToken"]})
    ).status_code == 401


async def test_logout_works_after_the_access_token_expired(
    api: Api, verified_visitor: VerifiedVisitor
) -> None:
    api.clock.advance(hours=1)
    body = {"refreshToken": verified_visitor.refresh_token}
    assert (await api.client.post(LOGOUT, json=body)).status_code == 204
    assert (await api.client.post(REFRESH, json=body)).status_code == 401


async def test_logout_twice_is_204(api: Api, verified_visitor: VerifiedVisitor) -> None:
    body = {"refreshToken": verified_visitor.refresh_token}
    for _ in range(2):
        assert (await api.client.post(LOGOUT, json=body)).status_code == 204


async def test_logout_ends_only_that_session(api: Api, verified_visitor: VerifiedVisitor) -> None:
    other = (await api.client.post(LOGIN, json=creds())).json()
    body = {"refreshToken": verified_visitor.refresh_token}
    assert (await api.client.post(LOGOUT, json=body)).status_code == 204
    still = await api.client.post(REFRESH, json={"refreshToken": other["refreshToken"]})
    assert still.status_code == 200


@pytest.mark.parametrize("prefix", ["hst_vr_", "hst_va_", "hst_ar_"])
async def test_logout_with_an_unknown_token_is_401(api: Api, prefix: str) -> None:
    response = await api.client.post(LOGOUT, json={"refreshToken": prefix + "A" * 43})
    assert response.status_code == 401
    assert response.json()["code"] == "unauthorized"


async def test_admin_token_on_a_visitor_route_is_403(api: Api) -> None:
    headers = {"Authorization": "Bearer hst_aa_" + "A" * 43}
    response = await api.client.post(LOGOUT_ALL, headers=headers)
    assert response.status_code == 403
    assert response.json()["code"] == "forbidden"


@pytest.mark.parametrize(
    "header",
    [
        None,
        "Bearer hst_vr_" + "A" * 43,
        "Basic dXNlcjpwYXNz",
        "Bearer ",
        "hst_va_" + "A" * 43,
    ],
)
async def test_missing_or_malformed_bearer_is_401(api: Api, header: str | None) -> None:
    headers = {"Authorization": header} if header is not None else {}
    response = await api.client.post(LOGOUT_ALL, headers=headers)
    assert response.status_code == 401
    assert response.json()["code"] == "unauthorized"
