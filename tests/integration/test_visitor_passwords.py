"""Forgot, reset and change password through the HTTP API (VA-03, VA-06, VA-07, SS-10)."""

import asyncio
from uuid import UUID

import httpx
import pytest

from app.modules.visitors.repository import VisitorRepository
from tests.integration.conftest import VISITOR_PASSWORD, Api, VerifiedVisitor

LOGIN = "/api/v1/auth/login"
REFRESH = "/api/v1/auth/refresh"
FORGOT = "/api/v1/auth/forgot-password"
RESET = "/api/v1/auth/reset-password"
CHANGE = "/api/v1/auth/change-password"
EMAIL = "asha@example.com"
NEW_PASSWORD = "a brand new pass phrase"


async def login(api: Api, password: str, email: str = EMAIL) -> httpx.Response:
    return await api.client.post(LOGIN, json={"email": email, "password": password})


async def forgot(api: Api, email: str = EMAIL) -> httpx.Response:
    return await api.client.post(FORGOT, json={"email": email})


async def reset_token(api: Api) -> str:
    assert (await forgot(api)).status_code == 202
    (message,) = await api.deliver()
    assert "http://localhost:3000/reset-password#token=hst_vp_" in message.text
    return message.text.split("#token=", 1)[1].split()[0]


async def reset(api: Api, token: str, password: str = NEW_PASSWORD) -> httpx.Response:
    return await api.client.post(RESET, json={"token": token, "password": password})


async def change(
    api: Api, visitor: VerifiedVisitor, current: str, new: str = NEW_PASSWORD
) -> httpx.Response:
    body = {"currentPassword": current, "newPassword": new}
    return await api.client.post(CHANGE, json=body, headers=visitor.auth)


def assert_code(response: httpx.Response, status: int, code: str) -> None:
    assert response.status_code == status, response.text
    assert response.json()["code"] == code


# Forgot password


async def test_forgot_password_same_answer_for_known_and_unknown_email(
    api: Api, verified_visitor: VerifiedVisitor
) -> None:
    known, unknown = await forgot(api, " ASHA@example.com "), await forgot(api, "no@example.com")
    for response in (known, unknown):
        assert response.status_code == 202
        assert response.content == b""
    assert [m.to for m in await api.deliver()] == [verified_visitor.email]


async def test_forgot_password_sends_nothing_to_a_disabled_visitor(
    api: Api, verified_visitor: VerifiedVisitor
) -> None:
    await api.set_status(verified_visitor.id, "disabled")
    assert (await forgot(api)).status_code == 202
    assert await api.deliver() == []


async def test_fourth_forgot_password_in_an_hour_is_429(api: Api) -> None:
    for _ in range(3):
        assert (await forgot(api)).status_code == 202
    limited = await forgot(api)
    assert_code(limited, 429, "rate_limited")
    assert int(limited.headers["retry-after"]) == limited.json()["retryAfter"] > 0


async def test_ipv6_addresses_of_one_customer_share_the_ip_limit(api: Api) -> None:
    async def ask(n: int, ip: str) -> int:
        body = {"email": f"v{n}@example.com"}
        return (await api.client.post(FORGOT, json=body, headers={"X-Client-IP": ip})).status_code

    codes = [await ask(n, f"2001:db8:1:2::{n + 1:x}") for n in range(11)]
    assert codes == [202] * 10 + [429]
    assert await ask(20, "2001:db8:1:3::1") == 202  # the neighbour is not affected


async def test_emails_asked_from_one_network_are_limited_to_100_per_hour(api: Api) -> None:
    async def ask(n: int) -> int:
        headers = {"X-Client-IP": f"198.51.100.{n // 10 + 1}"}
        body = {"email": f"v{n}@example.com"}
        return (await api.client.post(FORGOT, json=body, headers=headers)).status_code

    assert [await ask(n) for n in range(100)] == [202] * 100
    assert await ask(100) == 429


# Reset password


async def test_new_password_works_at_once_after_too_many_wrong_ones(
    api: Api, verified_visitor: VerifiedVisitor
) -> None:
    for _ in range(4):
        await login(api, "wrong password here")
    assert (await login(api, "wrong password here")).status_code == 429
    assert (await reset(api, await reset_token(api))).status_code == 204
    assert (await login(api, NEW_PASSWORD)).status_code == 200


async def test_reset_changes_the_password_and_ends_every_session(
    api: Api, verified_visitor: VerifiedVisitor
) -> None:
    second = (await login(api, VISITOR_PASSWORD)).json()
    done = await reset(api, await reset_token(api))
    assert done.status_code == 204
    assert done.content == b""
    for token in (verified_visitor.refresh_token, second["refreshToken"]):
        gone = await api.client.post(REFRESH, json={"refreshToken": token})
        assert_code(gone, 401, "session_expired")
    assert_code(await login(api, VISITOR_PASSWORD), 401, "invalid_credentials")
    assert (await login(api, NEW_PASSWORD)).status_code == 200


@pytest.mark.usefixtures("verified_visitor")
async def test_reset_link_expires_after_30_minutes(api: Api) -> None:
    token = await reset_token(api)
    api.clock.advance(minutes=30)
    assert_code(await reset(api, token), 401, "unauthorized")
    token = await reset_token(api)
    api.clock.advance(minutes=29)
    assert (await reset(api, token)).status_code == 204


@pytest.mark.usefixtures("verified_visitor")
async def test_reset_link_works_once(api: Api) -> None:
    token = await reset_token(api)
    assert (await reset(api, token)).status_code == 204
    assert_code(await reset(api, token, "yet another pass phrase"), 401, "unauthorized")


@pytest.mark.usefixtures("verified_visitor")
async def test_newer_reset_link_voids_the_older_one(api: Api) -> None:
    older, newer = await reset_token(api), await reset_token(api)
    assert_code(await reset(api, older), 401, "unauthorized")
    assert (await reset(api, newer)).status_code == 204


@pytest.mark.usefixtures("verified_visitor")
async def test_two_simultaneous_resets_with_one_link_give_one_success(api: Api) -> None:
    token = await reset_token(api)
    results = await asyncio.gather(reset(api, token), reset(api, token))
    assert sorted(r.status_code for r in results) == [204, 401]


async def test_sending_a_reset_email_cannot_deadlock_with_a_reset(
    api: Api, verified_visitor: VerifiedVisitor
) -> None:
    """The worker locks the visitor before their tokens, as every request does."""
    await reset_token(api)
    assert (await forgot(api)).status_code == 202
    async with api.db.sessionmaker() as session:
        repo = VisitorRepository(session)
        visitor_id = UUID(verified_visitor.id)
        await repo.by_id(visitor_id, for_update=True)
        sending = asyncio.create_task(api.deliver())
        await asyncio.sleep(0.3)
        assert not sending.done()
        await repo.supersede_action_tokens(visitor_id, "reset_password", api.clock.now())
        await session.commit()
    assert len(await sending) == 1


async def test_login_overlapping_a_reset_leaves_no_session(
    api: Api, verified_visitor: VerifiedVisitor, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The old password is checked, then the reset completes, then login goes on."""
    token = await reset_token(api)
    verify = api.services.hasher.verify

    async def verify_then_reset(stored: str | None, password: str) -> bool:
        matches = await verify(stored, password)
        monkeypatch.setattr(api.services.hasher, "verify", verify)
        assert (await reset(api, token)).status_code == 204
        return matches

    monkeypatch.setattr(api.services.hasher, "verify", verify_then_reset)
    assert_code(await login(api, VISITOR_PASSWORD), 401, "invalid_credentials")
    assert verified_visitor.id


async def test_reset_verifies_an_unverified_email(api: Api) -> None:
    signup = {
        "fullName": "Asha Karki",
        "email": EMAIL,
        "phone": "+9779800000000",
        "country": "NP",
        "password": VISITOR_PASSWORD,
        "acceptTerms": True,
        "termsVersion": "2026-12",
    }
    assert (await api.client.post("/api/v1/auth/signup", json=signup)).status_code == 202
    (verification,) = await api.deliver()
    verify_token = verification.text.split("#token=", 1)[1].split()[0]
    # The emailed token of one kind does not work as the other.
    assert_code(await reset(api, verify_token), 401, "unauthorized")
    assert (await reset(api, await reset_token(api))).status_code == 204
    assert (await login(api, NEW_PASSWORD)).status_code == 200


async def test_reset_refused_once_the_visitor_is_disabled(
    api: Api, verified_visitor: VerifiedVisitor
) -> None:
    token = await reset_token(api)
    await api.set_status(verified_visitor.id, "disabled")
    assert_code(await reset(api, token), 401, "unauthorized")


@pytest.mark.usefixtures("verified_visitor")
async def test_breached_password_keeps_the_reset_link_usable(api: Api) -> None:
    token = await reset_token(api)
    api.breach.breached.add("password123456")
    refused = await reset(api, token, "password123456")
    assert_code(refused, 422, "validation")
    (field,) = refused.json()["fields"]
    assert (field["path"], field["code"]) == ("password", "breached")
    assert (await reset(api, token)).status_code == 204


async def test_reset_limited_per_ip(api: Api) -> None:
    junk = "hst_vp_" + "A" * 43
    for _ in range(20):
        assert_code(await reset(api, junk), 401, "unauthorized")
    assert_code(await reset(api, junk), 429, "rate_limited")


# Change password


async def test_change_password_keeps_only_this_session(
    api: Api, verified_visitor: VerifiedVisitor
) -> None:
    other = (await login(api, VISITOR_PASSWORD)).json()
    assert (await change(api, verified_visitor, VISITOR_PASSWORD)).status_code == 204
    gone = await api.client.post(REFRESH, json={"refreshToken": other["refreshToken"]})
    assert_code(gone, 401, "session_expired")
    kept = await api.client.post(REFRESH, json={"refreshToken": verified_visitor.refresh_token})
    assert kept.status_code == 200
    assert (await login(api, NEW_PASSWORD)).status_code == 200


async def test_change_password_wrong_current_is_401_then_429(
    api: Api, verified_visitor: VerifiedVisitor
) -> None:
    for _ in range(3):
        wrong = await change(api, verified_visitor, "not my password")
        assert_code(wrong, 401, "invalid_credentials")
    limited = await change(api, verified_visitor, VISITOR_PASSWORD)
    assert_code(limited, 429, "rate_limited")
    assert limited.json()["retryAfter"] >= 1


async def test_change_password_voids_a_pending_reset_link(
    api: Api, verified_visitor: VerifiedVisitor
) -> None:
    token = await reset_token(api)
    assert (await change(api, verified_visitor, VISITOR_PASSWORD)).status_code == 204
    assert_code(await reset(api, token, "yet another pass phrase"), 401, "unauthorized")


async def test_change_password_breached_names_the_new_password_field(
    api: Api, verified_visitor: VerifiedVisitor
) -> None:
    api.breach.breached.add("password123456")
    refused = await change(api, verified_visitor, VISITOR_PASSWORD, "password123456")
    assert_code(refused, 422, "validation")
    assert [f["path"] for f in refused.json()["fields"]] == ["newPassword"]


async def test_change_password_needs_a_session(api: Api) -> None:
    body = {"currentPassword": VISITOR_PASSWORD, "newPassword": NEW_PASSWORD}
    assert_code(await api.client.post(CHANGE, json=body), 401, "unauthorized")


async def test_password_reset_and_change_email_the_owner(
    api: Api, verified_visitor: VerifiedVisitor
) -> None:
    assert (await change(api, verified_visitor, VISITOR_PASSWORD)).status_code == 204
    (changed,) = await api.deliver()
    assert (await reset(api, await reset_token(api), VISITOR_PASSWORD)).status_code == 204
    (was_reset,) = await api.deliver()
    for message in (changed, was_reset):
        assert message.to == verified_visitor.email
        assert message.subject == "Your Chautari password was changed"
        assert "http://localhost:3000/forgot-password" in message.text
        assert VISITOR_PASSWORD not in message.text
