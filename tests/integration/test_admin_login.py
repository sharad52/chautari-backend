"""The superadmin password step (SA-02, SA-03, SA-10, SA-11, RL-01, RL-02)."""

import asyncio
from typing import Any
from uuid import UUID

import httpx
import pytest
from sqlalchemy import text

from app.core.passwords import PasswordHasher
from app.main import create_app
from tests.helpers import UNREACHABLE_REDIS_URL, bff_headers, running_client
from tests.integration.conftest import ADMIN_EMAIL, ADMIN_PASSWORD, Api, make_verified_visitor

LOGIN = "/api/v1/admin/auth/login"


async def login(
    api: Api, email: str = ADMIN_EMAIL, password: str = ADMIN_PASSWORD, ip: str = "203.0.113.9"
) -> httpx.Response:
    body = {"email": email, "password": password}
    return await api.client.post(LOGIN, json=body, headers={"X-Client-IP": ip})


async def rows(api: Api, query: str) -> list[dict[str, Any]]:
    async with api.db.engine.connect() as conn:
        return [dict(row) for row in (await conn.execute(text(query))).mappings()]


async def test_login_returns_only_a_challenge(api: Api, admin_id: str) -> None:
    response = await login(api, email=" Maya@Example.com ")
    assert response.status_code == 200, response.text
    body = response.json()
    assert set(body) == {"mfaToken", "expiresAt", "enrolmentRequired"}
    assert body["mfaToken"].startswith("hst_am_")
    assert body["expiresAt"] == "2027-03-01T06:05:00Z"
    assert body["enrolmentRequired"] is True
    assert await rows(api, "SELECT id FROM admin_sessions") == []
    (challenge,) = await rows(api, "SELECT * FROM admin_mfa_challenges")
    assert body["mfaToken"].encode() not in challenge["token_hash"]
    (entry,) = await rows(api, "SELECT * FROM audit_logs WHERE action = 'admin.login'")
    assert (entry["action"], entry["outcome"]) == ("admin.login", "success")
    assert (entry["actor_id"], entry["actor_label"]) == (UUID(admin_id), "Maya Rai")


async def test_wrong_unknown_disabled_and_visitor_accounts_answer_alike(
    api: Api, admin_id: str, monkeypatch: pytest.MonkeyPatch
) -> None:
    visitor = await make_verified_visitor(api)
    hashed: list[str] = []
    verify = PasswordHasher._verify

    def counting(self: PasswordHasher, stored: str, password: str) -> bool:
        hashed.append(password)
        return verify(self, stored, password)

    monkeypatch.setattr(PasswordHasher, "_verify", counting)
    answers = [
        await login(api, password="not the right one"),
        await login(api, email="nobody@example.com"),
        await login(api, email=visitor.email, password=visitor.password),
    ]
    async with api.db.engine.begin() as conn:
        await conn.execute(text("UPDATE admin_users SET status = 'disabled'"))
    answers.append(await login(api))
    assert {answer.status_code for answer in answers} == {401}
    bodies = [{k: v for k, v in a.json().items() if k != "requestId"} for a in answers]
    assert bodies == [bodies[0]] * 4
    assert bodies[0]["code"] == "invalid_credentials"
    assert len(hashed) == 4
    assert admin_id not in str(bodies)


async def test_failed_login_is_audited_although_the_request_failed(api: Api, admin_id: str) -> None:
    response = await login(api, password="not the right one")
    (entry,) = await rows(api, "SELECT * FROM audit_logs WHERE action = 'admin.login'")
    assert (entry["action"], entry["outcome"]) == ("admin.login", "failure")
    assert (entry["actor_type"], entry["actor_id"]) == ("admin", UUID(admin_id))
    assert entry["ip_prefix"] == "203.0.113.0/24"
    assert entry["request_id"] == response.json()["requestId"]


async def test_unknown_email_is_audited_as_system_without_the_email(api: Api) -> None:
    await login(api, email="nobody@example.com")
    (entry,) = await rows(api, "SELECT * FROM audit_logs WHERE action = 'admin.login'")
    assert (entry["actor_type"], entry["actor_id"]) == ("system", None)
    assert (entry["actor_label"], entry["outcome"]) == ("System", "failure")
    assert "nobody" not in str(entry)


@pytest.mark.usefixtures("admin_id")
async def test_wait_after_three_failures_does_not_block_another_ip(api: Api) -> None:
    for _ in range(3):
        assert (await login(api, password="wrong")).status_code == 401
    waiting = await login(api)
    assert waiting.status_code == 429
    assert waiting.json()["code"] == "rate_limited"
    assert int(waiting.headers["Retry-After"]) == waiting.json()["retryAfter"] >= 1
    assert (await login(api, ip="198.51.100.7")).status_code == 200


@pytest.mark.usefixtures("admin_id")
async def test_parallel_guesses_get_no_extra_tries(api: Api) -> None:
    answers = await asyncio.gather(*(login(api, password=f"wrong {n}") for n in range(10)))
    assert sorted(a.status_code for a in answers) == [401] * 3 + [429] * 7


@pytest.mark.usefixtures("admin_id")
async def test_twenty_logins_per_ip_whatever_the_account(api: Api) -> None:
    answers = [await login(api, email=f"nobody{n}@example.com") for n in range(20)]
    assert {a.status_code for a in answers} == {401}
    assert (await login(api)).status_code == 429


async def test_login_answers_503_when_redis_is_down(api: Api, admin_id: str) -> None:
    settings = api.settings.model_copy(update={"redis_url": UNREACHABLE_REDIS_URL})
    async with running_client(create_app(settings, services=api.services)) as client:
        client.headers.update(bff_headers(settings))
        body = {"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}
        response = await client.post(LOGIN, json=body)
    assert response.status_code == 503
    assert response.json()["code"] == "server"
    assert admin_id not in response.text
    assert await rows(api, "SELECT id FROM admin_mfa_challenges") == []


@pytest.mark.usefixtures("admin_id")
async def test_fifth_failure_emails_the_owner_once(api: Api) -> None:
    """Counted per account, so guesses spread over many addresses are noticed too."""
    for n in range(4):
        await login(api, password="wrong", ip=f"198.51.100.{n}")
    assert await api.deliver() == []
    for n in range(4, 8):
        await login(api, password="wrong", ip=f"198.51.100.{n}")
    (message,) = await api.deliver()
    assert message.to == ADMIN_EMAIL
    assert "failed" in message.subject.lower()


async def test_failures_for_an_unknown_email_send_nothing(api: Api) -> None:
    for n in range(6):
        response = await login(api, email="nobody@example.com", ip=f"198.51.100.{n}")
        assert response.status_code == 401
    assert await api.deliver() == []


async def test_a_new_login_removes_expired_challenges(api: Api, admin_id: str) -> None:
    await login(api)
    api.clock.advance(minutes=6)
    await login(api)
    (challenge,) = await rows(api, "SELECT * FROM admin_mfa_challenges")
    assert challenge["admin_id"] == UUID(admin_id)
    assert challenge["expires_at"] > api.clock.now()
