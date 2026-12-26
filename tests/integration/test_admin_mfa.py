"""The second factor: enrolment, codes and recovery codes (SA-02, SA-04..SA-07, SS-01)."""

import asyncio
import re
from typing import Any

import httpx
import pytest
from fastapi.routing import iter_route_contexts
from sqlalchemy import text

from app.core.access import Access, route_access
from app.main import API_PREFIX, create_app
from tests.integration.conftest import (
    ADMIN_EMAIL,
    ADMIN_PASSWORD,
    Api,
    EnrolledAdmin,
    admin_challenge,
    enrol_admin,
)

AUTH = "/api/v1/admin/auth"
SESSION_KEYS = {
    "accessToken",
    "accessTokenExpiresAt",
    "refreshToken",
    "refreshTokenExpiresAt",
    "admin",
}


async def post(api: Api, path: str, **body: str) -> httpx.Response:
    return await api.client.post(f"{AUTH}/{path}", json=body)


async def verify(api: Api, token: str, code: str) -> httpx.Response:
    return await post(api, "mfa/verify", mfaToken=token, code=code)


async def recover(api: Api, token: str, code: str) -> httpx.Response:
    return await post(api, "mfa/verify", mfaToken=token, recoveryCode=code)


def wrong(code: str) -> str:
    return f"{(int(code) + 1) % 1_000_000:06d}"


async def rows(api: Api, query: str) -> list[dict[str, Any]]:
    async with api.db.engine.connect() as conn:
        return [dict(row) for row in (await conn.execute(text(query))).mappings()]


async def audited(api: Api) -> list[tuple[str, str]]:
    entries = await rows(api, "SELECT action, outcome FROM audit_logs ORDER BY id")
    return [(entry["action"], entry["outcome"]) for entry in entries]


@pytest.mark.usefixtures("admin_id")
async def test_enrol_confirm_signs_in_and_returns_ten_codes_once(api: Api) -> None:
    token = await admin_challenge(api)
    start = (await post(api, "mfa/enrol", mfaToken=token)).json()
    assert set(start) == {"otpauthUri", "secret"}
    assert f"secret={start['secret']}" in start["otpauthUri"]
    code = EnrolledAdmin("", start["secret"], [], "", "").code(api)

    refused = await post(api, "mfa/enrol/confirm", mfaToken=token, code=wrong(code))
    assert (refused.status_code, refused.json()["code"]) == (401, "invalid_mfa_code")
    done = await post(api, "mfa/enrol/confirm", mfaToken=token, code=code)
    assert done.status_code == 200, done.text
    body = done.json()
    assert set(body) == SESSION_KEYS | {"recoveryCodes"}
    assert body["accessToken"].startswith("hst_aa_")
    assert body["refreshToken"].startswith("hst_ar_")
    assert body["accessTokenExpiresAt"] == "2027-03-01T06:05:00Z"
    assert body["refreshTokenExpiresAt"] == "2027-03-01T14:00:00Z"
    assert (body["admin"]["mfaEnrolled"], body["admin"]["role"]) == (True, "superadmin")
    assert len(set(body["recoveryCodes"])) == 10
    for recovery_code in body["recoveryCodes"]:
        assert re.fullmatch(r"[A-Z2-9]{5}-[A-Z2-9]{5}", recovery_code)

    again = await post(api, "mfa/enrol/confirm", mfaToken=token, code=code)
    assert (again.status_code, again.json()["code"]) == (401, "unauthorized")
    assert (await audited(api))[-2:] == [
        ("admin.mfa.enrol", "failure"),
        ("admin.mfa.enrol", "success"),
    ]
    (message,) = await api.deliver()
    assert message.to == ADMIN_EMAIL


async def test_secret_and_codes_are_not_readable_in_the_database(
    api: Api, enrolled_admin: EnrolledAdmin
) -> None:
    await post(api, "mfa/enrol", mfaToken=await admin_challenge(api))
    tables = await rows(api, "SELECT tablename FROM pg_tables WHERE schemaname = current_schema()")
    stored = ""
    for table in tables:
        stored += str(await rows(api, f"SELECT * FROM {table['tablename']}"))  # noqa: S608
    assert ADMIN_EMAIL in stored
    raw = [enrolled_admin.secret, enrolled_admin.access_token, enrolled_admin.refresh_token]
    for value in raw + enrolled_admin.recovery_codes:
        assert value not in stored


@pytest.mark.usefixtures("admin_id")
async def test_enrol_is_403_after_24_hours(api: Api) -> None:
    api.clock.advance(hours=23, minutes=59)
    in_time = await admin_challenge(api)
    start = await post(api, "mfa/enrol", mfaToken=in_time)
    assert start.status_code == 200
    api.clock.advance(minutes=2)
    code = EnrolledAdmin("", start.json()["secret"], [], "", "").code(api)
    late = await post(api, "mfa/enrol/confirm", mfaToken=in_time, code=code)
    assert (late.status_code, late.json()["code"]) == (403, "forbidden")
    assert (await post(api, "mfa/enrol", mfaToken=await admin_challenge(api))).status_code == 403


async def test_enrol_is_403_when_already_enrolled(api: Api, enrolled_admin: EnrolledAdmin) -> None:
    token = await admin_challenge(api)
    assert (await post(api, "mfa/enrol", mfaToken=token)).status_code == 403
    code = enrolled_admin.code(api)
    confirm = await post(api, "mfa/enrol/confirm", mfaToken=token, code=code)
    assert confirm.status_code == 403


@pytest.mark.usefixtures("admin_id")
async def test_steps_out_of_order_are_403(api: Api) -> None:
    token = await admin_challenge(api)
    unprepared = await post(api, "mfa/enrol/confirm", mfaToken=token, code="123456")
    assert unprepared.status_code == 403
    not_enrolled = await verify(api, token, "123456")
    assert (not_enrolled.status_code, not_enrolled.json()["code"]) == (403, "forbidden")


async def test_code_signs_in_with_a_new_session(api: Api, enrolled_admin: EnrolledAdmin) -> None:
    response = await verify(api, await admin_challenge(api), enrolled_admin.code(api))
    assert response.status_code == 200, response.text
    assert set(response.json()) == SESSION_KEYS
    assert response.json()["admin"] == {
        "id": enrolled_admin.id,
        "email": ADMIN_EMAIL,
        "name": "Maya Rai",
        "role": "superadmin",
        "status": "active",
        "mfaEnrolled": True,
        "lastLoginAt": "2027-03-01T06:00:30Z",
    }
    assert len(await rows(api, "SELECT id FROM admin_sessions")) == 2
    assert (await audited(api))[-1] == ("admin.mfa", "success")


async def test_used_code_is_refused_even_on_a_new_challenge(
    api: Api, enrolled_admin: EnrolledAdmin
) -> None:
    code = enrolled_admin.code(api)
    assert (await verify(api, await admin_challenge(api), code)).status_code == 200
    replayed = await verify(api, await admin_challenge(api), code)
    assert (replayed.status_code, replayed.json()["code"]) == (401, "invalid_mfa_code")
    api.clock.advance(seconds=30)
    fresh = await verify(api, await admin_challenge(api), enrolled_admin.code(api))
    assert fresh.status_code == 200


@pytest.mark.parametrize("kind", ["code", "recoveryCode"])
async def test_two_simultaneous_uses_of_one_code_give_one_session(
    api: Api, enrolled_admin: EnrolledAdmin, kind: str
) -> None:
    code = enrolled_admin.code(api) if kind == "code" else enrolled_admin.recovery_codes[0]
    tokens = [await admin_challenge(api), await admin_challenge(api)]
    answers = await asyncio.gather(
        *(post(api, "mfa/verify", **{"mfaToken": token, kind: code}) for token in tokens)
    )
    assert sorted(answer.status_code for answer in answers) == [200, 401]
    assert len(await rows(api, "SELECT id FROM admin_sessions")) == 2


async def test_fifth_wrong_code_voids_the_challenge(
    api: Api, enrolled_admin: EnrolledAdmin
) -> None:
    token = await admin_challenge(api)
    code = enrolled_admin.code(api)
    for _ in range(5):
        refused = await verify(api, token, wrong(code))
        assert (refused.status_code, refused.json()["code"]) == (401, "invalid_mfa_code")
    void = await verify(api, token, code)
    assert (void.status_code, void.json()["code"]) == (401, "unauthorized")
    assert (await audited(api))[-1] == ("admin.mfa", "failure")
    subjects = [message.subject for message in await api.deliver()]
    assert "Failed sign-ins to your admin account" in subjects
    assert (await verify(api, await admin_challenge(api), code)).status_code == 200


async def test_new_challenges_do_not_give_unlimited_guesses(
    api: Api, enrolled_admin: EnrolledAdmin
) -> None:
    code = enrolled_admin.code(api)
    first, second = await admin_challenge(api), await admin_challenge(api)
    for _ in range(5):
        assert (await verify(api, first, wrong(code))).status_code == 401
    assert (await verify(api, second, wrong(code))).status_code == 401
    assert (await verify(api, second, wrong(code))).status_code == 429


async def test_challenge_works_once(api: Api, enrolled_admin: EnrolledAdmin) -> None:
    token = await admin_challenge(api)
    assert (await verify(api, token, enrolled_admin.code(api))).status_code == 200
    api.clock.advance(seconds=30)
    again = await verify(api, token, enrolled_admin.code(api))
    assert (again.status_code, again.json()["code"]) == (401, "unauthorized")


async def test_challenge_expires_after_5_minutes(api: Api, enrolled_admin: EnrolledAdmin) -> None:
    token = await admin_challenge(api)
    api.clock.advance(minutes=5)
    late = await verify(api, token, enrolled_admin.code(api))
    assert (late.status_code, late.json()["code"]) == (401, "unauthorized")


async def test_challenge_is_void_once_the_admin_is_disabled(
    api: Api, enrolled_admin: EnrolledAdmin
) -> None:
    token = await admin_challenge(api)
    async with api.db.engine.begin() as conn:
        await conn.execute(text("UPDATE admin_users SET status = 'disabled'"))
    assert (await verify(api, token, enrolled_admin.code(api))).status_code == 401


async def test_challenge_token_opens_nothing_else(api: Api, enrolled_admin: EnrolledAdmin) -> None:
    token = await admin_challenge(api)
    opened = []
    checked = 0
    for route in iter_route_contexts(create_app(api.settings).routes):
        path = route.path or ""
        if not path.startswith(API_PREFIX + "/"):
            continue
        signed_in = route_access(route) & {Access.VISITOR, Access.SUPERADMIN}
        if not signed_in and not path.endswith(("/refresh", "/logout")):
            continue
        checked += 1
        for method in route.methods or ():
            response = await api.client.request(
                method,
                path.replace("{", "").replace("}", ""),
                json={"refreshToken": token},
                headers={"Authorization": f"Bearer {token}"},
            )
            if response.status_code != 401:
                opened.append((method, path, response.status_code))
    assert checked >= 5
    assert opened == []
    assert enrolled_admin.access_token != token


async def test_recovery_code_is_case_insensitive_single_use_audited_and_emailed(
    api: Api, enrolled_admin: EnrolledAdmin
) -> None:
    await api.deliver()
    code = enrolled_admin.recovery_codes[3]
    response = await recover(api, await admin_challenge(api), f" {code.lower()} ")
    assert response.status_code == 200, response.text
    assert (await audited(api))[-1] == ("admin.mfa.recovery_code", "success")
    subjects = [message.subject for message in await api.deliver()]
    assert subjects == ["A recovery code was used"]
    assert len(await rows(api, "SELECT id FROM admin_recovery_codes")) == 9

    again = await recover(api, await admin_challenge(api), code)
    assert (again.status_code, again.json()["code"]) == (401, "invalid_mfa_code")
    assert (await audited(api))[-1] == ("admin.mfa.recovery_code", "failure")


async def test_recovery_code_of_another_admin_is_refused(
    api: Api, enrolled_admin: EnrolledAdmin
) -> None:
    other = await enrol_admin(api, "second@example.com")
    assert other.id != enrolled_admin.id
    refused = await recover(api, await admin_challenge(api), other.recovery_codes[0])
    assert refused.status_code == 401
    assert len(await rows(api, "SELECT id FROM admin_recovery_codes")) == 20


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"code": "123456", "recoveryCode": "ABCDE-23456"},
        {"code": "12345"},
        {"code": "１２３４５６"},  # noqa: RUF001  # full-width digits
        {"recoveryCode": "ABCDE23456"},
        {"code": "123456", "adminId": "x"},
    ],
)
async def test_exactly_one_of_code_and_recovery_code(api: Api, body: dict[str, str]) -> None:
    response = await post(api, "mfa/verify", mfaToken="hst_am_" + "x" * 43, **body)
    assert (response.status_code, response.json()["code"]) == (422, "validation")


async def test_new_device_login_emails_the_owner(api: Api, enrolled_admin: EnrolledAdmin) -> None:
    await api.deliver()
    same = await verify(api, await admin_challenge(api), enrolled_admin.code(api))
    assert same.status_code == 200
    assert await api.deliver() == []
    api.clock.advance(seconds=30)
    body = {"email": ADMIN_EMAIL, "password": ADMIN_PASSWORD}
    headers = {"X-Client-IP": "198.51.100.7", "X-Client-User-Agent": "Firefox/140"}
    token = (await api.client.post(f"{AUTH}/login", json=body, headers=headers)).json()["mfaToken"]
    code = {"mfaToken": token, "code": enrolled_admin.code(api)}
    response = await api.client.post(f"{AUTH}/mfa/verify", json=code, headers=headers)
    assert response.status_code == 200
    (message,) = await api.deliver()
    assert (message.to, message.subject) == (ADMIN_EMAIL, "New sign-in to your admin account")
    assert "198.51.100.0/24" in message.text
    assert "198.51.100.7" not in message.text
