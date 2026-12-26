"""Token and network primitives (SS-02, DS-01, D9)."""

import hmac

import pytest
from pydantic import SecretStr

from app.core.security import (
    TokenPrefix,
    client_network,
    derive_token,
    hash_token,
    ip_prefix,
    new_token,
    secrets_equal,
)

KEY = SecretStr("k" * 48)


def test_new_token_has_prefix_and_256_bits() -> None:
    token = new_token(TokenPrefix.VISITOR_ACCESS)
    assert token.startswith("hst_va_")
    assert len(token) == len("hst_va_") + 43  # 32 random bytes, base64url without padding


def test_new_tokens_differ() -> None:
    assert new_token(TokenPrefix.VISITOR_REFRESH) != new_token(TokenPrefix.VISITOR_REFRESH)


def test_prefixes_are_the_agreed_ones() -> None:
    assert {p.value for p in TokenPrefix} == {
        "hst_va_",
        "hst_vr_",
        "hst_ve_",
        "hst_vp_",
        "hst_aa_",
        "hst_ar_",
        "hst_am_",
    }


def test_hash_token_is_32_bytes_and_stable() -> None:
    token = new_token(TokenPrefix.VERIFY_EMAIL)
    assert len(hash_token(token)) == 32
    assert hash_token(token) == hash_token(token)
    assert hash_token(token) != hash_token(token + "x")


def test_derive_token_is_deterministic_and_key_bound() -> None:
    parent = new_token(TokenPrefix.VISITOR_REFRESH)
    first = derive_token(KEY, parent, "access", TokenPrefix.VISITOR_ACCESS)
    assert first == derive_token(KEY, parent, "access", TokenPrefix.VISITOR_ACCESS)
    assert first.startswith("hst_va_")
    assert len(first) == len("hst_va_") + 43
    assert first != derive_token(SecretStr("o" * 48), parent, "access", TokenPrefix.VISITOR_ACCESS)
    assert first != derive_token(KEY, parent, "refresh", TokenPrefix.VISITOR_ACCESS)
    assert first != derive_token(KEY, parent + "x", "access", TokenPrefix.VISITOR_ACCESS)


def test_secrets_equal_uses_compare_digest(monkeypatch: pytest.MonkeyPatch) -> None:
    calls: list[object] = []
    original = hmac.compare_digest

    def spy(a: bytes, b: bytes) -> bool:
        calls.append(a)
        return original(a, b)

    monkeypatch.setattr("app.core.security.hmac.compare_digest", spy)
    assert secrets_equal("abc", "abc")
    assert not secrets_equal(b"abc", b"abd")
    assert len(calls) == 2


@pytest.mark.parametrize(
    ("ip", "prefix"),
    [
        ("203.0.113.9", "203.0.113.0/24"),
        ("2001:db8:1:2::1", "2001:db8:1::/48"),
        ("::ffff:203.0.113.9", "203.0.113.0/24"),
    ],
)
def test_ip_prefix(ip: str, prefix: str) -> None:
    assert ip_prefix(ip) == prefix


@pytest.mark.parametrize(
    ("ip", "network"),
    [
        ("203.0.113.9", "203.0.113.9/32"),
        ("::ffff:203.0.113.9", "203.0.113.9/32"),
        ("2001:db8:1:2:3:4:5:6", "2001:db8:1:2::/64"),
    ],
)
def test_client_network(ip: str, network: str) -> None:
    assert client_network(ip) == network
