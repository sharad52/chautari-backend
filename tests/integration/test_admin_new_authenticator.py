"""Moving to a new authenticator app while signed in (F§13)."""

import asyncio
from typing import Any

import httpx
from sqlalchemy import text

from app.core import totp
from app.modules.admins.accounts import AdminAccountService
from tests.integration.conftest import ADMIN_EMAIL, ADMIN_PASSWORD, Api, EnrolledAdmin
from tests.integration.conftest import admin_challenge as challenge
from tests.integration.test_admin_security import bearer, field_of
from tests.integration.test_admin_sessions import (
    AUTH,
    last_audit,
    me,
    reauth,
    refused,
    second_session,
)

ROTATE = f"{AUTH}/mfa/rotate"


def shown(api: Api, secret: str, *, steps: int = 0) -> str:
    """What an app with this secret shows now, or some steps of 30 seconds later."""
    now = int(api.clock.now().timestamp()) // totp.STEP_SECONDS
    return totp.code_at(secret, now + steps)


async def start(api: Api, token: str) -> httpx.Response:
    return await api.client.post(ROTATE, headers=bearer(token))


async def confirm(api: Api, token: str, code: str) -> httpx.Response:
    return await api.client.post(f"{ROTATE}/confirm", json={"code": code}, headers=bearer(token))


async def sign_in(api: Api, **proof: str) -> httpx.Response:
    body = {"mfaToken": await challenge(api)} | proof
    return await api.client.post(f"{AUTH}/mfa/verify", json=body)


async def started(api: Api, admin: EnrolledAdmin) -> str:
    """Prove it with the current app and start. The new secret."""
    proven = await reauth(api, admin.access_token, code=admin.code(api))
    assert proven.status_code == 200, proven.text
    made = await start(api, admin.access_token)
    assert made.status_code == 200, made.text
    return str(made.json()["secret"])


async def test_needs_a_code_and_not_the_password(api: Api, enrolled_admin: EnrolledAdmin) -> None:
    token = enrolled_admin.access_token
    assert refused(await start(api, token)) == (403, "reauth_required")
    await reauth(api, token, password=ADMIN_PASSWORD)
    assert refused(await start(api, token)) == (403, "reauth_required")
    await reauth(api, token, code=enrolled_admin.code(api))
    made = await start(api, token)
    assert made.status_code == 200, made.text
    assert await last_audit(api) == ("admin.mfa.rotate.start", "success")
    assert set(made.json()) == {"otpauthUri", "secret"}
    secret = made.json()["secret"]
    assert secret != enrolled_admin.secret
    assert f"secret={secret}" in made.json()["otpauthUri"]


async def test_moves_to_the_new_app(api: Api, enrolled_admin: EnrolledAdmin) -> None:
    token = enrolled_admin.access_token
    other = await second_session(api, enrolled_admin)
    api.clock.advance(seconds=30)
    secret = await started(api, enrolled_admin)
    await api.deliver()
    api.clock.advance(seconds=30)
    # Until it is confirmed, only the old app counts.
    assert (await sign_in(api, code=shown(api, secret))).status_code == 401
    assert (await sign_in(api, code=enrolled_admin.code(api))).status_code == 200

    # In the same half minute as a code of the old app: another secret, another code.
    done = await confirm(api, token, shown(api, secret))
    assert (done.status_code, done.content) == (204, b"")
    assert await last_audit(api) == ("admin.mfa.rotate.confirm", "success")
    # A code counts once, and the old app is finished.
    assert (await sign_in(api, code=shown(api, secret))).status_code == 401
    api.clock.advance(seconds=30)
    assert (await sign_in(api, code=enrolled_admin.code(api))).status_code == 401
    assert (await sign_in(api, code=shown(api, secret))).status_code == 200
    assert (await me(api, token)).json()["recoveryCodesLeft"] == 10
    assert (await me(api, other["accessToken"])).status_code == 200
    subjects = [mail.subject for mail in await api.deliver()]
    assert subjects == ["Your admin account uses a new authenticator"]
    assert refused(await confirm(api, token, shown(api, secret, steps=1))) == (409, "invalid_state")


async def test_wrong_code(api: Api, enrolled_admin: EnrolledAdmin) -> None:
    token = enrolled_admin.access_token
    secret = await started(api, enrolled_admin)
    api.clock.advance(seconds=30)
    for wrong in (enrolled_admin.code(api), shown(api, secret, steps=50)):
        assert field_of(await confirm(api, token, wrong)) == (422, "code", "incorrect")
        assert await last_audit(api) == ("admin.mfa.rotate.confirm", "failure")
    assert refused(await confirm(api, token, "12345")) == (422, "validation")
    assert (await confirm(api, token, shown(api, secret))).status_code == 204


async def test_guessing_is_limited(api: Api, enrolled_admin: EnrolledAdmin) -> None:
    secret = await started(api, enrolled_admin)
    answers = [
        await confirm(api, enrolled_admin.access_token, shown(api, secret, steps=50 + number))
        for number in range(11)
    ]
    assert refused(answers[-1]) == (429, "rate_limited")
    assert answers[0].status_code == 422


async def test_nothing_waits(api: Api, enrolled_admin: EnrolledAdmin) -> None:
    token = enrolled_admin.access_token
    assert refused(await confirm(api, token, "123456")) == (409, "invalid_state")
    first = await started(api, enrolled_admin)
    second = (await start(api, token)).json()["secret"]
    assert (await confirm(api, token, shown(api, first))).status_code == 422
    for _ in range(2):  # stay signed in
        api.clock.advance(minutes=4, seconds=55)
        session = await sign_in(api, code=enrolled_admin.code(api))
        token = session.json()["accessToken"]
    api.clock.advance(seconds=10)
    assert refused(await confirm(api, token, shown(api, second))) == (409, "invalid_state")


async def test_a_reset_on_the_server_forgets_the_new_app(
    api: Api, enrolled_admin: EnrolledAdmin
) -> None:
    await started(api, enrolled_admin)
    async with api.db.sessionmaker() as session:
        await AdminAccountService(session, api.services).reset_mfa(ADMIN_EMAIL)
    async with api.db.engine.connect() as conn:
        query = "SELECT new_totp_secret, new_totp_expires_at FROM admin_users"
        assert (await conn.execute(text(query))).one() == (None, None)


async def test_the_new_secret_is_not_readable(api: Api, enrolled_admin: EnrolledAdmin) -> None:
    secret = await started(api, enrolled_admin)
    async with api.db.engine.connect() as conn:
        admins: Any = (await conn.execute(text("SELECT * FROM admin_users"))).all()
        entries: Any = (await conn.execute(text("SELECT * FROM audit_logs"))).all()
        messages: Any = (await conn.execute(text("SELECT * FROM outbox_messages"))).all()
    assert secret not in f"{admins} {entries} {messages}"


async def test_a_lost_phone(api: Api, enrolled_admin: EnrolledAdmin) -> None:
    """The page says: sign in with a recovery code, then set up a new app here."""
    signed_in = await sign_in(api, recoveryCode=enrolled_admin.recovery_codes[0])
    token = signed_in.json()["accessToken"]
    assert (await me(api, token)).json()["reauthUntil"] is not None
    made = await start(api, token)
    assert made.status_code == 200, made.text
    done = await confirm(api, token, shown(api, made.json()["secret"]))
    assert done.status_code == 204


async def test_a_recovery_code_is_proof_for_5_minutes(
    api: Api, enrolled_admin: EnrolledAdmin
) -> None:
    signed_in = await sign_in(api, recoveryCode=enrolled_admin.recovery_codes[0])
    api.clock.advance(minutes=4, seconds=59)
    token = signed_in.json()["accessToken"]
    assert (await start(api, token)).status_code == 200
    pair = await api.client.post(
        f"{AUTH}/refresh", json={"refreshToken": signed_in.json()["refreshToken"]}
    )
    api.clock.advance(seconds=1)
    late = await start(api, pair.json()["accessToken"])
    assert refused(late) == (403, "reauth_required")


async def test_an_ordinary_sign_in_is_no_proof(api: Api, enrolled_admin: EnrolledAdmin) -> None:
    session = await second_session(api, enrolled_admin)
    assert refused(await start(api, session["accessToken"])) == (403, "reauth_required")


async def test_a_stolen_session_and_the_password_cannot_replace_the_app(
    api: Api, enrolled_admin: EnrolledAdmin
) -> None:
    """The way round: new recovery codes, then a sign-in with one of them as the proof."""
    stolen = enrolled_admin.access_token
    await reauth(api, stolen, password=ADMIN_PASSWORD)
    refusal = await api.client.post(f"{AUTH}/mfa/recovery-codes", headers=bearer(stolen))
    assert refused(refusal) == (403, "reauth_required")
    assert refused(await start(api, stolen)) == (403, "reauth_required")
    assert (await sign_in(api, recoveryCode=enrolled_admin.recovery_codes[0])).status_code == 200


async def test_confirmed_twice_at_once(api: Api, enrolled_admin: EnrolledAdmin) -> None:
    secret = await started(api, enrolled_admin)
    code = shown(api, secret)
    answers = await asyncio.gather(
        *(confirm(api, enrolled_admin.access_token, code) for _ in range(2))
    )
    assert sorted(answer.status_code for answer in answers) == [204, 409]


async def test_disabling_on_the_server_forgets_the_new_app(
    api: Api, enrolled_admin: EnrolledAdmin
) -> None:
    await started(api, enrolled_admin)
    async with api.db.sessionmaker() as session:
        await AdminAccountService(session, api.services).disable(ADMIN_EMAIL, force=True)
    async with api.db.engine.connect() as conn:
        query = "SELECT new_totp_secret, new_totp_expires_at FROM admin_users"
        assert (await conn.execute(text(query))).one() == (None, None)
