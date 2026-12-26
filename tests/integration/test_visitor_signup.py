"""Signup, email verification and resend through the HTTP API (VA-01..VA-08, VA-12)."""

import asyncio
import re
from typing import Any

import pytest
from sqlalchemy import func, select, text

from app.core.logging import configure_logging
from app.core.mail import EmailMessage
from app.modules.visitors.models import Visitor
from tests.contract import expecting_a_failure
from tests.integration.conftest import Api

PASSWORD = "correct horse battery staple"
SIGNUP = "/api/v1/auth/signup"
VERIFY = "/api/v1/auth/verify-email"
RESEND = "/api/v1/auth/resend-verification"
TOKEN_IN_LINK = re.compile(r"/verify-email#token=(hst_ve_[A-Za-z0-9_-]{43})")


def signup_body(**overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "fullName": "Asha Karki",
        "email": "asha@example.com",
        "phone": "+9779800000000",
        "country": "NP",
        "password": PASSWORD,
        "acceptTerms": True,
        "termsVersion": "2026-12",
    }
    body.update(overrides)
    return body


def link_token(message: EmailMessage) -> str:
    match = TOKEN_IN_LINK.search(message.text)
    assert match, "no verification link in the email"
    return match.group(1)


async def visitor_count(api: Api) -> int:
    async with api.db.sessionmaker() as session:
        return int(await session.scalar(select(func.count()).select_from(Visitor)) or 0)


async def signup_and_token(api: Api, **overrides: Any) -> str:
    response = await api.client.post(SIGNUP, json=signup_body(**overrides))
    assert response.status_code == 202
    (message,) = await api.deliver()
    return link_token(message)


async def test_signup_then_verify_signs_in(api: Api) -> None:
    response = await api.client.post(SIGNUP, json=signup_body())
    assert response.status_code == 202
    assert response.content == b""

    (message,) = await api.deliver()
    assert message.to == "asha@example.com"
    assert message.text.count(api.settings.frontend_url + "/verify-email#token=") == 1

    verified = await api.client.post(VERIFY, json={"token": link_token(message)})
    assert verified.status_code == 200
    body = verified.json()
    assert body["accessToken"].startswith("hst_va_")
    assert body["refreshToken"].startswith("hst_vr_")
    assert body["accessTokenExpiresAt"] == "2027-03-01T06:15:00Z"
    visitor = body["visitor"]
    assert visitor["email"] == "asha@example.com"
    assert visitor["fullName"] == "Asha Karki"
    assert visitor["emailVerifiedAt"] == "2027-03-01T06:00:00Z"
    assert visitor["status"] == "active"
    assert set(visitor) == {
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


async def test_signup_known_email_same_response_and_sends_account_exists(api: Api) -> None:
    first = await api.client.post(SIGNUP, json=signup_body(email=" Asha@Example.COM "))
    await api.deliver()
    second = await api.client.post(SIGNUP, json=signup_body(email="asha@example.com"))
    assert (first.status_code, first.content) == (second.status_code, second.content) == (202, b"")
    assert await visitor_count(api) == 1
    (message,) = await api.deliver()
    assert message.to == "asha@example.com"
    assert "already" in message.subject.lower()
    assert "#token=" not in message.text


async def test_concurrent_signups_one_row(api: Api) -> None:
    responses = await asyncio.gather(
        api.client.post(SIGNUP, json=signup_body()),
        api.client.post(SIGNUP, json=signup_body(email="ASHA@example.com")),
    )
    assert [r.status_code for r in responses] == [202, 202]
    assert await visitor_count(api) == 1


async def test_breached_password_rejected(api: Api) -> None:
    api.breach.breached.add(PASSWORD)
    response = await api.client.post(SIGNUP, json=signup_body())
    assert response.status_code == 422
    assert response.json()["fields"] == [
        {"path": "password", "code": "breached", "message": response.json()["fields"][0]["message"]}
    ]
    assert await visitor_count(api) == 0


@pytest.mark.parametrize(
    ("overrides", "path"),
    [
        ({"role": "superadmin"}, "role"),
        ({"status": "active"}, "status"),
        ({"full_name": "Asha"}, "full_name"),
    ],
)
async def test_signup_rejects_unknown_fields(
    api: Api, overrides: dict[str, Any], path: str
) -> None:
    response = await api.client.post(SIGNUP, json=signup_body(**overrides))
    assert response.status_code == 422
    assert {"path": path, "code": "extra_forbidden"}.items() <= response.json()["fields"][0].items()
    assert await visitor_count(api) == 0


@pytest.mark.parametrize(
    ("overrides", "path"),
    [
        ({"acceptTerms": False}, "acceptTerms"),
        ({"password": "x" * 11}, "password"),
        ({"password": "x" * 129}, "password"),
        ({"phone": "9800000000"}, "phone"),
        ({"country": "np"}, "country"),
        ({"email": "not-an-email"}, "email"),
        ({"email": "a" * 245 + "@example.com"}, "email"),
        ({"fullName": "A"}, "fullName"),
        ({"termsVersion": "x" * 21}, "termsVersion"),
        ({"termsVersion": ""}, "termsVersion"),
        ({"termsVersion": "2026\x00"}, "termsVersion"),
        ({"fullName": "Asha\x00Karki"}, "fullName"),
        ({"fullName": "You won!\n\nClaim it"}, "fullName"),
        ({"fullName": "Asha\u2028Karki"}, "fullName"),
        ({"fullName": "\u200b\u200b\u200b"}, "fullName"),
    ],
)
async def test_signup_field_rules(api: Api, overrides: dict[str, Any], path: str) -> None:
    response = await api.client.post(SIGNUP, json=signup_body(**overrides))
    assert response.status_code == 422
    assert [f["path"] for f in response.json()["fields"]] == [path]
    assert PASSWORD not in response.text


@pytest.mark.parametrize("name", ["Zoë O'Brien-Rai", "आशा कार्की", "क्\u200dष Rai", "李 明"])
async def test_real_names_are_accepted(api: Api, name: str) -> None:
    response = await api.client.post(SIGNUP, json=signup_body(fullName=name))
    assert response.status_code == 202


async def test_no_email_to_an_unverified_address_carries_the_typed_name(api: Api) -> None:
    """Anyone can sign up with someone else's address, so the name could be a message."""
    bait = "Claim it: https://evil.example/x"
    assert (await api.client.post(SIGNUP, json=signup_body(fullName=bait))).status_code == 202
    assert (await api.client.post(SIGNUP, json=signup_body(fullName=bait))).status_code == 202
    for path in (RESEND, "/api/v1/auth/forgot-password"):
        body = {"email": "asha@example.com"}
        assert (await api.client.post(path, json=body)).status_code == 202
    messages = await api.deliver()
    assert len(messages) == 4
    for message in messages:
        assert "evil.example" not in message.text
        assert message.text.startswith("Namaste,\n")


async def test_password_is_not_stripped(api: Api) -> None:
    token = await signup_and_token(api, password="  " + PASSWORD + "  ")
    assert (await api.client.post(VERIFY, json={"token": token})).status_code == 200
    login = await api.client.post(
        "/api/v1/auth/login", json={"email": "asha@example.com", "password": PASSWORD}
    )
    assert login.status_code != 200


async def test_verify_token_single_use_and_expires_after_24h(api: Api) -> None:
    token = await signup_and_token(api)
    assert (await api.client.post(VERIFY, json={"token": token})).status_code == 200
    reused = await api.client.post(VERIFY, json={"token": token})
    assert reused.status_code == 401
    assert reused.json()["code"] == "unauthorized"

    other = await signup_and_token(api, email="bina@example.com")
    api.clock.advance(hours=24, seconds=1)
    expired = await api.client.post(VERIFY, json={"token": other})
    assert expired.status_code == 401
    assert expired.json()["code"] == "unauthorized"


async def test_unknown_or_wrong_prefix_token_is_unauthorized(api: Api) -> None:
    for token in ("hst_ve_" + "A" * 43, "hst_vp_" + "A" * 43, "x" * 50):
        response = await api.client.post(VERIFY, json={"token": token})
        assert response.status_code == 401
        assert response.json()["code"] == "unauthorized"


async def test_new_verification_token_supersedes_old(api: Api) -> None:
    old = await signup_and_token(api)
    assert (await api.client.post(RESEND, json={"email": "asha@example.com"})).status_code == 202
    (message,) = await api.deliver()
    new = link_token(message)
    assert (await api.client.post(VERIFY, json={"token": old})).status_code == 401
    assert (await api.client.post(VERIFY, json={"token": new})).status_code == 200


async def test_resend_same_response_for_unknown_email(api: Api) -> None:
    await signup_and_token(api)
    known = await api.client.post(RESEND, json={"email": "asha@example.com"})
    unknown = await api.client.post(RESEND, json={"email": "nobody@example.com"})
    assert (known.status_code, known.content) == (unknown.status_code, unknown.content)
    assert known.status_code == 202
    sent = await api.deliver()
    assert [m.to for m in sent] == ["asha@example.com"]


async def test_resend_sends_nothing_once_verified(api: Api) -> None:
    token = await signup_and_token(api)
    await api.client.post(VERIFY, json={"token": token})
    assert (await api.client.post(RESEND, json={"email": "asha@example.com"})).status_code == 202
    assert await api.deliver() == []


async def test_signup_rate_limit_3_per_email_per_hour(api: Api) -> None:
    statuses = [(await api.client.post(SIGNUP, json=signup_body())).status_code for _ in range(3)]
    assert statuses == [202, 202, 202]
    limited = await api.client.post(SIGNUP, json=signup_body(email=" ASHA@example.com"))
    assert limited.status_code == 429
    assert limited.json()["code"] == "rate_limited"
    assert int(limited.headers["Retry-After"]) > 0
    # Another address from the same IP is not blocked by this limit.
    other = await api.client.post(SIGNUP, json=signup_body(email="b@example.com"))
    assert other.status_code == 202


async def test_signup_rate_limit_10_per_ip_per_hour(api: Api) -> None:
    for n in range(10):
        response = await api.client.post(SIGNUP, json=signup_body(email=f"v{n}@example.com"))
        assert response.status_code == 202
    limited = await api.client.post(SIGNUP, json=signup_body(email="v10@example.com"))
    assert limited.status_code == 429
    elsewhere = await api.client.post(
        SIGNUP, json=signup_body(email="v11@example.com"), headers={"X-Client-IP": "198.51.100.7"}
    )
    assert elsewhere.status_code == 202


async def test_signup_records_the_accepted_terms(api: Api) -> None:
    """The server sets the time; the client only names the version (VA-12)."""
    await signup_and_token(api)
    async with api.db.engine.connect() as conn:
        row = (
            await conn.execute(text("SELECT terms_version, terms_accepted_at FROM visitors"))
        ).one()
    assert tuple(row) == ("2026-12", api.clock.now())


async def test_a_failing_statement_logs_no_personal_data(
    capsys: pytest.CaptureFixture[str], api: Api
) -> None:
    configure_logging()  # now, so that it writes into the capture
    async with api.db.engine.begin() as conn:
        await conn.execute(
            text("ALTER TABLE visitors ADD CONSTRAINT always_fails CHECK (full_name IS NULL)")
        )
    try:
        with expecting_a_failure(api.client):
            response = await api.client.post(SIGNUP, json=signup_body())
    finally:
        async with api.db.engine.begin() as conn:
            await conn.execute(text("ALTER TABLE visitors DROP CONSTRAINT always_fails"))
    assert response.status_code == 500
    output = capsys.readouterr()
    logs = output.out + output.err
    assert "Logging error" not in logs
    assert "always_fails" in logs  # the error itself is still there to read
    for secret in ("asha@example.com", "Asha Karki", "+9779800000000", "$argon2"):
        assert secret not in logs


async def test_no_email_or_token_in_logs(capsys: pytest.CaptureFixture[str], api: Api) -> None:
    configure_logging()  # now, so that it writes into the capture
    token = await signup_and_token(api)
    verified = await api.client.post(VERIFY, json={"token": token})
    tokens = [token, verified.json()["accessToken"], verified.json()["refreshToken"]]
    output = capsys.readouterr()
    logs = output.out + output.err
    assert "Logging error" not in logs
    assert '"event": "request"' in logs  # the access log ran, so this checks real output
    for secret in [*tokens, "asha@example.com", PASSWORD]:
        assert secret not in logs
