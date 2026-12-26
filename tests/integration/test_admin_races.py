"""What happens when a command or a second request lands in the middle of a superadmin
request, and the limits that hold when someone already has the password."""

import asyncio
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from app.main import create_app
from app.modules.admins.accounts import AccountError, AdminAccountService
from tests.helpers import UNREACHABLE_REDIS_URL, bff_headers, running_client
from tests.integration.conftest import (
    ADMIN_EMAIL,
    ADMIN_PASSWORD,
    Api,
    EnrolledAdmin,
    admin_challenge,
    enrol_admin,
)

AUTH = "/api/v1/admin/auth"
NEW_PASSWORD = "another long admin phrase"
LOCK_WAIT_S = 0.3


async def scalar(api: Api, query: str) -> Any:
    async with api.db.engine.connect() as conn:
        return await conn.scalar(text(query))


async def open_sessions(api: Api) -> int:
    count = await scalar(api, "SELECT count(*) FROM admin_sessions WHERE revoked_at IS NULL")
    return int(count)


def during_the_password_check(api: Api, monkeypatch: pytest.MonkeyPatch, command: str) -> None:
    """Run an admin command right after the next password was checked."""
    verify = api.services.hasher.verify

    async def verify_then_command(stored: str | None, password: str) -> bool:
        matches = await verify(stored, password)
        monkeypatch.setattr(api.services.hasher, "verify", verify)
        async with api.db.sessionmaker() as session:
            service = AdminAccountService(session, api.services)
            if command == "reset_password":
                await service.reset_password(ADMIN_EMAIL, NEW_PASSWORD)
            else:
                await service.reset_mfa(ADMIN_EMAIL)
        return matches

    monkeypatch.setattr(api.services.hasher, "verify", verify_then_command)


@pytest.mark.usefixtures("enrolled_admin")
async def test_login_overlapping_a_password_reset_gets_no_challenge(
    api: Api, monkeypatch: pytest.MonkeyPatch
) -> None:
    during_the_password_check(api, monkeypatch, "reset_password")
    body = {"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}
    response = await api.client.post(f"{AUTH}/login", json=body)
    assert (response.status_code, response.json()["code"]) == (401, "invalid_credentials")
    assert await scalar(api, "SELECT count(*) FROM admin_mfa_challenges") == 0


async def test_reauth_overlapping_an_mfa_reset_is_refused(
    api: Api, enrolled_admin: EnrolledAdmin, monkeypatch: pytest.MonkeyPatch
) -> None:
    during_the_password_check(api, monkeypatch, "reset_mfa")
    response = await api.client.post(
        f"{AUTH}/reauth", json={"password": ADMIN_PASSWORD}, headers=enrolled_admin.auth
    )
    assert (response.status_code, response.json()["code"]) == (401, "session_expired")
    recorded = "SELECT count(*) FROM audit_logs WHERE action = 'admin.reauth'"
    assert await scalar(api, f"{recorded} AND outcome = 'success'") == 0


async def test_mfa_reset_during_a_code_check_leaves_no_session(
    api: Api, enrolled_admin: EnrolledAdmin
) -> None:
    body = {"mfaToken": await admin_challenge(api), "code": enrolled_admin.code(api)}
    async with api.db.sessionmaker() as session:
        await session.execute(text("SELECT id FROM admin_users FOR UPDATE"))
        checking = asyncio.create_task(api.client.post(f"{AUTH}/mfa/verify", json=body))
        await asyncio.sleep(LOCK_WAIT_S)
        assert not checking.done()
        await AdminAccountService(session, api.services).reset_mfa(ADMIN_EMAIL)
    assert (await checking).status_code == 401
    assert await open_sessions(api) == 0


async def test_two_tabs_refreshing_at_once_get_the_same_pair(
    api: Api, enrolled_admin: EnrolledAdmin
) -> None:
    async def refresh() -> httpx.Response:
        body = {"refreshToken": enrolled_admin.refresh_token}
        return await api.client.post(f"{AUTH}/refresh", json=body)

    async with api.db.sessionmaker() as session:  # both must arrive before either finishes
        await session.execute(text("SELECT id FROM admin_session_tokens FOR UPDATE"))
        tabs = [asyncio.create_task(refresh()) for _ in range(2)]
        await asyncio.sleep(LOCK_WAIT_S)
        assert not any(tab.done() for tab in tabs)
        await session.rollback()
    first, second = await asyncio.gather(*tabs)
    assert (first.status_code, second.status_code) == (200, 200)
    assert first.json() == second.json()


@pytest.mark.usefixtures("enrolled_admin")
async def test_two_disables_at_once_leave_one_active_admin(api: Api) -> None:
    await enrol_admin(api, "second@example.com")

    async def disable(email: str) -> None:
        async with api.db.sessionmaker() as session:
            await AdminAccountService(session, api.services).disable(email, force=False)

    async with api.db.sessionmaker() as session:
        await session.execute(text("SELECT id FROM admin_users FOR UPDATE"))
        both = [asyncio.create_task(disable(e)) for e in (ADMIN_EMAIL, "second@example.com")]
        await asyncio.sleep(LOCK_WAIT_S)
        await session.rollback()
    results = await asyncio.gather(*both, return_exceptions=True)
    assert [type(result) for result in results if result is not None] == [AccountError]
    assert await scalar(api, "SELECT count(*) FROM admin_users WHERE status = 'active'") == 1


async def test_thirty_codes_per_account_from_any_address_but_recovery_codes_still_work(
    api: Api, enrolled_admin: EnrolledAdmin
) -> None:
    """A stolen password must not buy endless guesses, nor lock out the owner."""
    wrong = f"{(int(enrolled_admin.code(api)) + 1) % 1_000_000:06d}"
    answers = []
    for n in range(6):
        token = await admin_challenge(api)
        body = {"mfaToken": token, "code": wrong}
        headers = {"X-Client-IP": f"198.51.100.{n}"}
        for _ in range(5):
            response = await api.client.post(f"{AUTH}/mfa/verify", json=body, headers=headers)
            answers.append(response.status_code)
    assert answers == [401] * 29 + [429]  # setting up the authenticator used one
    owner = {"X-Client-IP": "203.0.113.50"}
    token = await admin_challenge(api)
    by_code = {"mfaToken": token, "code": enrolled_admin.code(api)}
    refused = await api.client.post(f"{AUTH}/mfa/verify", json=by_code, headers=owner)
    assert refused.status_code == 429
    by_recovery = {"mfaToken": token, "recoveryCode": enrolled_admin.recovery_codes[0]}
    accepted = await api.client.post(f"{AUTH}/mfa/verify", json=by_recovery, headers=owner)
    assert accepted.status_code == 200, accepted.text


async def test_codes_and_reauth_answer_503_when_redis_is_down(
    api: Api, enrolled_admin: EnrolledAdmin
) -> None:
    proof = {"code": enrolled_admin.code(api)}
    owner = enrolled_admin.auth
    assert (await api.client.post(f"{AUTH}/reauth", json=proof, headers=owner)).status_code == 200
    assert (await api.client.post(f"{AUTH}/mfa/rotate", headers=owner)).status_code == 200
    code = {"mfaToken": await admin_challenge(api), "code": enrolled_admin.code(api)}
    settings = api.settings.model_copy(update={"redis_url": UNREACHABLE_REDIS_URL})
    async with running_client(create_app(settings, services=api.services)) as client:
        client.headers.update(bff_headers(settings))
        verify = await client.post(f"{AUTH}/mfa/verify", json=code)
        reauth = await client.post(
            f"{AUTH}/reauth", json={"password": ADMIN_PASSWORD}, headers=enrolled_admin.auth
        )
        me = await client.get(f"{AUTH}/me", headers=enrolled_admin.auth)
        move = await client.post(f"{AUTH}/mfa/rotate/confirm", json=proof, headers=owner)
        passwords = {"currentPassword": ADMIN_PASSWORD, "newPassword": NEW_PASSWORD}
        change = await client.post(f"{AUTH}/password", json=passwords, headers=owner)
    assert (move.status_code, change.status_code) == (503, 503)
    assert (verify.status_code, reauth.status_code, me.status_code) == (503, 503, 200)
