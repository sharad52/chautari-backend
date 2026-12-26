"""My security: a signed-in superadmin changes the password, ends sessions and renews the
recovery codes (F§13, SS-09, SS-10, SS-12, SA-06)."""

import asyncio
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from app.modules.admins.accounts import AdminAccountService
from tests.helpers import captured_logs
from tests.integration.conftest import ADMIN_EMAIL, ADMIN_PASSWORD, Api, EnrolledAdmin
from tests.integration.test_admin_sessions import (
    AUTH,
    last_audit,
    me,
    refresh,
    refused,
    second_session,
)

NEW_PASSWORD = "yaks prefer the high road"


async def change(
    api: Api, token: str, current: str = ADMIN_PASSWORD, new: str = NEW_PASSWORD, **headers: str
) -> httpx.Response:
    body = {"currentPassword": current, "newPassword": new}
    headers = {"Authorization": f"Bearer {token}"} | headers
    return await api.client.post(f"{AUTH}/password", json=body, headers=headers)


async def login(api: Api, password: str) -> httpx.Response:
    body = {"email": ADMIN_EMAIL, "password": password}
    return await api.client.post(f"{AUTH}/login", json=body)


def field_of(response: httpx.Response) -> tuple[int, str, str]:
    (field,) = response.json()["fields"]
    return response.status_code, field["path"], field["code"]


async def test_change_password(api: Api, enrolled_admin: EnrolledAdmin) -> None:
    other = await second_session(api, enrolled_admin)
    waiting = (await login(api, ADMIN_PASSWORD)).json()["mfaToken"]
    await api.deliver()
    api.clock.advance(seconds=30)
    done = await change(api, enrolled_admin.access_token)
    assert (done.status_code, done.content) == (204, b"")
    assert await last_audit(api) == ("admin.password.change", "success")

    assert (await me(api, enrolled_admin.access_token)).status_code == 200
    assert refused(await me(api, other["accessToken"])) == (401, "session_expired")
    assert refused(await refresh(api, other["refreshToken"])) == (401, "session_expired")
    # Whoever got half-way in with the old password does not get further.
    body = {"mfaToken": waiting, "code": enrolled_admin.code(api)}
    assert (await api.client.post(f"{AUTH}/mfa/verify", json=body)).status_code == 401
    assert (await login(api, ADMIN_PASSWORD)).status_code == 401
    assert (await login(api, NEW_PASSWORD)).status_code == 200
    (mail,) = await api.deliver()
    assert (mail.to, mail.subject) == (ADMIN_EMAIL, "Your admin password was changed")
    assert "every other session" in mail.text


async def test_wrong_current_password(api: Api, enrolled_admin: EnrolledAdmin) -> None:
    other = await second_session(api, enrolled_admin)
    await api.deliver()
    wrong = await change(api, enrolled_admin.access_token, "not the right one")
    assert field_of(wrong) == (422, "currentPassword", "incorrect")
    assert await last_audit(api) == ("admin.password.change", "failure")
    assert (await me(api, other["accessToken"])).status_code == 200
    assert (await login(api, ADMIN_PASSWORD)).status_code == 200
    assert await api.deliver() == []


async def test_wrong_passwords_are_limited_per_account(
    api: Api, enrolled_admin: EnrolledAdmin
) -> None:
    other = await second_session(api, enrolled_admin)
    for token in (enrolled_admin.access_token, other["accessToken"], other["accessToken"]):
        assert (await change(api, token, "not the right one")).status_code == 422
    limited = await change(api, enrolled_admin.access_token, **{"X-Client-IP": "198.51.100.9"})
    assert refused(limited) == (429, "rate_limited")
    assert limited.json()["retryAfter"] >= 1
    await asyncio.sleep(limited.json()["retryAfter"])  # Redis has a clock of its own
    assert (await change(api, enrolled_admin.access_token)).status_code == 204
    again = await change(api, enrolled_admin.access_token, "not the right one")
    assert again.status_code == 422  # the count started again


async def test_five_wrong_passwords_warn_the_owner(api: Api, enrolled_admin: EnrolledAdmin) -> None:
    await api.deliver()
    for _ in range(4):
        await login(api, "not the right one") if _ < 2 else await change(
            api, enrolled_admin.access_token, "not the right one"
        )
    assert await api.deliver() == []
    await change(api, enrolled_admin.access_token, "not the right one")
    (mail,) = await api.deliver()
    assert mail.subject == "Failed sign-ins to your admin account"


async def test_the_new_password_has_rules(api: Api, enrolled_admin: EnrolledAdmin) -> None:
    api.breach.breached.add("password123456")
    token = enrolled_admin.access_token
    same = await change(api, token, new=ADMIN_PASSWORD)
    assert field_of(same) == (422, "newPassword", "reused")
    assert field_of(await change(api, token, new="password123456"))[1:] == (
        "newPassword",
        "breached",
    )
    for length in (11, 129):
        assert field_of(await change(api, token, new="x" * length))[:2] == (422, "newPassword")
    body = {"currentPassword": ADMIN_PASSWORD, "newPassword": NEW_PASSWORD, "email": "a@b.co"}
    extra = await api.client.post(f"{AUTH}/password", json=body, headers=enrolled_admin.auth)
    assert extra.status_code == 422
    assert (await login(api, ADMIN_PASSWORD)).status_code == 200


async def test_changed_twice_at_once(api: Api, enrolled_admin: EnrolledAdmin) -> None:
    other = await second_session(api, enrolled_admin)
    passwords = ("the first new phrase", "the second new phrase")
    answers = await asyncio.gather(
        change(api, enrolled_admin.access_token, new=passwords[0]),
        change(api, other["accessToken"], new=passwords[1]),
    )
    assert sorted(answer.status_code for answer in answers) == [204, 401]
    won = [answer.status_code for answer in answers].index(204)
    assert (await login(api, passwords[won])).status_code == 200
    assert (await login(api, passwords[1 - won])).status_code == 401


async def test_the_same_form_sent_twice(api: Api, enrolled_admin: EnrolledAdmin) -> None:
    answers = await asyncio.gather(*(change(api, enrolled_admin.access_token) for _ in range(2)))
    assert sorted(answer.status_code for answer in answers) == [204, 422]


async def test_reset_on_the_server_meanwhile(
    api: Api, enrolled_admin: EnrolledAdmin, monkeypatch: pytest.MonkeyPatch
) -> None:
    make_hash = api.services.hasher.hash

    async def hash_then_reset(password: str) -> str:
        made = await make_hash(password)
        monkeypatch.setattr(api.services.hasher, "hash", make_hash)
        async with api.db.sessionmaker() as session:
            service = AdminAccountService(session, api.services)
            await service.reset_password(ADMIN_EMAIL, "set on the server just now")
        return made

    monkeypatch.setattr(api.services.hasher, "hash", hash_then_reset)
    late = await change(api, enrolled_admin.access_token)
    assert refused(late) == (401, "session_expired")
    assert (await login(api, "set on the server just now")).status_code == 200


async def test_passwords_are_not_logged_or_recorded(
    api: Api, enrolled_admin: EnrolledAdmin
) -> None:
    with captured_logs() as logs:
        wrong = await change(api, enrolled_admin.access_token, "not the right one")
        done = await change(api, enrolled_admin.access_token)
    assert (wrong.status_code, done.status_code) == (422, 204)
    async with api.db.engine.connect() as conn:
        entries: Any = (await conn.execute(text("SELECT * FROM audit_logs"))).all()
        sent: Any = (await conn.execute(text("SELECT payload FROM outbox_messages"))).all()
    everything = f"{logs} {entries} {sent}"
    for secret in (ADMIN_PASSWORD, NEW_PASSWORD, "not the right one", ADMIN_EMAIL):
        assert secret not in everything
