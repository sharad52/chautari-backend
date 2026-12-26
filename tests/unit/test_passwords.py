"""Argon2id hashing off the event loop and the breached-password check (VA-01, D3)."""

import hashlib

import httpx
import pytest
from argon2 import PasswordHasher as Argon2Hasher

from app.core.passwords import DisabledBreachChecker, HibpBreachChecker, PasswordHasher

FAST = {"time_cost": 1, "memory_kib": 8192}


async def test_hasher_roundtrip_and_argon2id() -> None:
    hasher = PasswordHasher(**FAST)
    stored = await hasher.hash("correct horse battery")
    assert stored.startswith("$argon2id$")
    assert await hasher.verify(stored, "correct horse battery")
    assert not await hasher.verify(stored, "correct horse batterY")


async def test_password_is_not_stripped() -> None:
    hasher = PasswordHasher(**FAST)
    stored = await hasher.hash(" spaces around ")
    assert not await hasher.verify(stored, "spaces around")


async def test_verify_with_no_stored_hash_runs_argon2(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[str] = []
    original = Argon2Hasher.verify

    def spy(self: Argon2Hasher, stored: str, password: str) -> bool:
        calls.append(stored)
        return original(self, stored, password)

    monkeypatch.setattr(Argon2Hasher, "verify", spy)
    assert not await PasswordHasher(**FAST).verify(None, "anything at all")
    assert len(calls) == 1
    assert calls[0].startswith("$argon2id$")


async def test_garbage_stored_hash_is_false_not_error() -> None:
    assert not await PasswordHasher(**FAST).verify("not-a-hash", "anything at all")


async def test_needs_rehash_when_parameters_change() -> None:
    weak = await PasswordHasher(time_cost=1, memory_kib=8192).hash("correct horse battery")
    assert PasswordHasher(time_cost=2, memory_kib=8192).needs_rehash(weak)
    assert not PasswordHasher(time_cost=1, memory_kib=8192).needs_rehash(weak)


def _range_body(password: str, count: int) -> str:
    suffix = hashlib.sha1(password.encode(), usedforsecurity=False).hexdigest().upper()[5:]
    return f"0018A45C4D1DEF81644B54AB7F969B88D65:1\r\n{suffix}:{count}\r\n"


def _checker(handler: httpx.MockTransport) -> HibpBreachChecker:
    return HibpBreachChecker(httpx.AsyncClient(transport=handler))


async def test_hibp_detects_breached_password() -> None:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, text=_range_body("password1234", 42))

    assert await _checker(httpx.MockTransport(handle)).is_breached("password1234")
    assert seen[0].headers["add-padding"] == "true"


async def test_hibp_padding_entries_with_zero_count_are_not_breaches() -> None:
    def handle(_: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=_range_body("password1234", 0))

    assert not await _checker(httpx.MockTransport(handle)).is_breached("password1234")


async def test_hibp_sends_only_five_char_prefix() -> None:
    seen: list[httpx.Request] = []

    def handle(request: httpx.Request) -> httpx.Response:
        seen.append(request)
        return httpx.Response(200, text="")

    password = "a unique passphrase 1"
    await _checker(httpx.MockTransport(handle)).is_breached(password)
    digest = hashlib.sha1(password.encode(), usedforsecurity=False).hexdigest().upper()
    url = str(seen[0].url)
    assert url == f"https://api.pwnedpasswords.com/range/{digest[:5]}"
    assert digest[5:] not in url
    assert password not in url
    assert seen[0].content == b""


async def test_hibp_fails_open_on_timeout() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    assert not await _checker(httpx.MockTransport(handle)).is_breached("password1234")


async def test_hibp_fails_open_on_server_error() -> None:
    def handle(_: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    assert not await _checker(httpx.MockTransport(handle)).is_breached("password1234")


async def test_disabled_checker_never_reports_a_breach() -> None:
    assert not await DisabledBreachChecker().is_breached("password1234")


def test_create_app_keeps_given_services() -> None:
    from app.core.services import Services  # noqa: PLC0415
    from app.core.storage import Storage  # noqa: PLC0415
    from app.main import create_app  # noqa: PLC0415
    from tests.helpers import FakeClock, StaticBreachChecker, make_settings  # noqa: PLC0415

    services = Services(
        clock=FakeClock(),
        hasher=PasswordHasher(**FAST),
        breach_checker=StaticBreachChecker(),
        storage=Storage(make_settings()),
    )
    assert create_app(make_settings(), services=services).state.services is services


def test_create_app_builds_services_from_settings() -> None:
    from app.main import create_app  # noqa: PLC0415
    from tests.helpers import make_settings  # noqa: PLC0415

    services = create_app(make_settings(breach_check_enabled=True)).state.services
    assert isinstance(services.breach_checker, HibpBreachChecker)
    assert isinstance(
        create_app(make_settings()).state.services.breach_checker, DisabledBreachChecker
    )
