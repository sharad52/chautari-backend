"""My security: a signed-in superadmin changes the password, ends sessions and renews the
recovery codes (F§13, SS-09, SS-10, SS-12, SA-06)."""

import asyncio
import re
import time
from typing import Any

import httpx
import pytest
from sqlalchemy import text

from app.modules.admins.accounts import AdminAccountService
from tests.helpers import captured_logs
from tests.integration.conftest import (
    ADMIN_EMAIL,
    ADMIN_PASSWORD,
    Api,
    EnrolledAdmin,
    admin_challenge,
    enrol_admin,
)
from tests.integration.test_admin_sessions import (
    AUTH,
    last_audit,
    me,
    reauth,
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
    # Redis times the wait with the wall clock, which can step back (it does under WSL):
    # a plain sleep may then end too early.
    over = time.time() + limited.json()["retryAfter"]
    while (left := over - time.time()) >= 0:  # noqa: ASYNC110
        await asyncio.sleep(left + 0.01)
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
    assert await last_audit(api) == ("admin.password.change", "failure")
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


def bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def sessions(api: Api, token: str) -> list[dict[str, Any]]:
    found = await api.client.get(f"{AUTH}/sessions", headers=bearer(token))
    assert found.status_code == 200, found.text
    listed: list[dict[str, Any]] = found.json()
    return listed


async def end(api: Api, token: str, session_id: str) -> httpx.Response:
    return await api.client.delete(f"{AUTH}/sessions/{session_id}", headers=bearer(token))


async def end_others(api: Api, token: str) -> httpx.Response:
    return await api.client.post(f"{AUTH}/sessions/revoke-others", headers=bearer(token))


async def last_entry(api: Api) -> dict[str, Any]:
    query = "SELECT action, entity_type, entity_id, changes FROM audit_logs ORDER BY id DESC"
    async with api.db.engine.connect() as conn:
        return dict((await conn.execute(text(f"{query} LIMIT 1"))).mappings().one())


async def test_sessions(api: Api, enrolled_admin: EnrolledAdmin) -> None:
    other = await second_session(api, enrolled_admin)
    api.clock.advance(seconds=30)
    stranger = await enrol_admin(api, "stranger@example.com")
    headers = {"X-Client-IP": "2001:db8:1:2:3::4", "X-Client-User-Agent": "Phone" + "x" * 300}
    body = {"mfaToken": await admin_challenge(api), "code": enrolled_admin.code(api)}
    phone = await api.client.post(f"{AUTH}/mfa/verify", json=body, headers=headers)
    assert phone.status_code == 200, phone.text
    await me(api, other["accessToken"])
    api.clock.advance(seconds=1)

    found = await api.client.get(f"{AUTH}/sessions", headers=enrolled_admin.auth)
    listed = found.json()
    assert [item["current"] for item in listed] == [True, False, False]
    # This client names no browser, so the field is missing rather than null.
    assert set(listed[0]) == {"id", "createdAt", "lastSeenAt", "ipPrefix", "current"}
    seen = [item["lastSeenAt"] for item in listed]
    assert seen == sorted(seen, reverse=True)
    (from_phone,) = [item for item in listed if item.get("userAgent", "").startswith("Phone")]
    assert len(from_phone["userAgent"]) == 200
    assert from_phone["ipPrefix"] == "2001:db8:1::/48"
    assert "2001:db8:1:2" not in found.text
    assert len(await sessions(api, stranger.access_token)) == 1


async def test_sessions_that_ended_are_not_listed(api: Api, enrolled_admin: EnrolledAdmin) -> None:
    """Idle for 15 minutes, or 8 hours old: nobody logged out, but they are over."""
    idle = await second_session(api, enrolled_admin)
    (idle_id,) = [
        item["id"] for item in await sessions(api, idle["accessToken"]) if item["current"]
    ]
    pair = {"refreshToken": enrolled_admin.refresh_token}
    for _ in range(4):
        api.clock.advance(minutes=4)
        pair = (await refresh(api, pair["refreshToken"])).json()
        assert (await me(api, pair["accessToken"])).status_code == 200
    (only,) = await sessions(api, pair["accessToken"])
    assert only["current"]
    gone = await end(api, pair["accessToken"], idle_id)
    assert refused(gone) == (404, "not_found")

    async with api.db.engine.begin() as conn:  # still busy, but the 8 hours are over
        query = "UPDATE admin_sessions SET last_seen_at = :now, absolute_expires_at = :now"
        now = api.clock.now()
        await conn.execute(text(f"{query} WHERE id = :id"), {"now": now, "id": idle_id})
    assert len(await sessions(api, pair["accessToken"])) == 1


async def test_end_one_session(api: Api, enrolled_admin: EnrolledAdmin) -> None:
    other = await second_session(api, enrolled_admin)
    api.clock.advance(seconds=30)
    stranger = await enrol_admin(api, "stranger@example.com")
    (theirs,) = await sessions(api, stranger.access_token)
    ids = {item["current"]: item["id"] for item in await sessions(api, enrolled_admin.access_token)}
    token = enrolled_admin.access_token

    assert refused(await end(api, token, ids[True])) == (409, "invalid_state")
    assert refused(await end(api, token, theirs["id"])) == (404, "not_found")
    assert (await me(api, stranger.access_token)).status_code == 200
    assert (await end(api, token, ids[False])).status_code == 204
    assert await last_entry(api) == {
        "action": "admin.session.revoke",
        "entity_type": "session",
        "entity_id": ids[False],
        "changes": [],
    }
    assert refused(await me(api, other["accessToken"])) == (401, "session_expired")
    assert refused(await refresh(api, other["refreshToken"])) == (401, "session_expired")
    assert refused(await end(api, token, ids[False])) == (404, "not_found")
    assert refused(await end(api, token, "not-an-id")) == (422, "validation")
    assert (await me(api, token)).status_code == 200


async def test_end_the_other_sessions(api: Api, enrolled_admin: EnrolledAdmin) -> None:
    others = []
    for _ in range(2):
        others.append(await second_session(api, enrolled_admin))
        api.clock.advance(seconds=30)
    stranger = await enrol_admin(api, "stranger@example.com")
    for left in (2, 0):
        done = await end_others(api, enrolled_admin.access_token)
        assert (done.status_code, done.content) == (204, b"")
        entry = await last_entry(api)
        assert entry["action"] == "admin.session.revoke_others"
        assert entry["changes"] == [{"path": "sessionsSignedOut", "from": None, "to": left}]
    for other in others:
        assert (await me(api, other["accessToken"])).status_code == 401
    assert (await me(api, enrolled_admin.access_token)).status_code == 200
    assert (await me(api, stranger.access_token)).status_code == 200


async def new_codes(api: Api, token: str) -> httpx.Response:
    return await api.client.post(f"{AUTH}/mfa/recovery-codes", headers=bearer(token))


async def use_code(api: Api, code: str) -> int:
    body = {"mfaToken": await admin_challenge(api), "recoveryCode": code}
    return (await api.client.post(f"{AUTH}/mfa/verify", json=body)).status_code


async def test_new_recovery_codes(api: Api, enrolled_admin: EnrolledAdmin) -> None:
    token = enrolled_admin.access_token
    await api.deliver()
    assert refused(await new_codes(api, token)) == (403, "reauth_required")
    assert await use_code(api, enrolled_admin.recovery_codes[0]) == 200
    await api.deliver()
    # The new codes sign in without the app, so the password is not enough to get them.
    await api.confirm_password()
    assert refused(await new_codes(api, token)) == (403, "reauth_required")
    await reauth(api, token, code=enrolled_admin.code(api))
    made = await new_codes(api, token)
    assert made.status_code == 200, made.text
    assert await last_audit(api) == ("admin.recovery_codes.new", "success")
    codes = made.json()["recoveryCodes"]
    assert set(made.json()) == {"recoveryCodes"}
    assert len(set(codes)) == 10
    assert all(re.fullmatch(r"[A-Z2-9]{5}-[A-Z2-9]{5}", code) for code in codes)
    assert not set(codes) & set(enrolled_admin.recovery_codes)
    assert (await me(api, token)).json()["recoveryCodesLeft"] == 10
    (mail,) = await api.deliver()
    assert mail.subject == "New recovery codes for your admin account"
    assert not any(code in mail.text for code in codes)

    assert await use_code(api, enrolled_admin.recovery_codes[1]) == 401
    assert await use_code(api, codes[0]) == 200
    assert await use_code(api, codes[0]) == 401
    async with api.db.engine.connect() as conn:
        stored = (await conn.execute(text("SELECT * FROM admin_recovery_codes"))).all()
        entries = (await conn.execute(text("SELECT * FROM audit_logs"))).all()
    assert not any(code in f"{stored} {entries}" for code in codes)


async def test_new_codes_while_an_old_one_is_used(api: Api, enrolled_admin: EnrolledAdmin) -> None:
    await reauth(api, enrolled_admin.access_token, code=enrolled_admin.code(api))
    body = {
        "mfaToken": await admin_challenge(api),
        "recoveryCode": enrolled_admin.recovery_codes[0],
    }
    made, used = await asyncio.gather(
        new_codes(api, enrolled_admin.access_token),
        api.client.post(f"{AUTH}/mfa/verify", json=body),
    )
    assert made.status_code == 200, made.text
    assert used.status_code in {200, 401}  # before the change, or not at all
    shown = (await me(api, enrolled_admin.access_token)).json()
    assert shown["recoveryCodesLeft"] == 10
