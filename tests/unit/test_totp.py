"""TOTP (RFC 6238) and the encryption of its secret (SA-04)."""

from datetime import UTC, datetime, timedelta

import pytest
from pydantic import SecretStr

from app.core import crypto, totp
from tests.helpers import random_fernet_key

RFC_SECRET = "GEZDGNBVGY3TQOJQGEZDGNBVGY3TQOJQ"  # "12345678901234567890", from RFC 6238


@pytest.mark.parametrize(
    ("seconds", "code"),
    [
        (59, "287082"),
        (1111111109, "081804"),
        (1111111111, "050471"),
        (1234567890, "005924"),
        (2000000000, "279037"),
        (20000000000, "353130"),
    ],
)
def test_totp_matches_the_rfc_6238_vectors(seconds: int, code: str) -> None:
    now = datetime.fromtimestamp(seconds, UTC)
    assert totp.code_at(RFC_SECRET, seconds // 30) == code
    assert totp.matching_step(RFC_SECRET, code, now) == seconds // 30


def test_one_step_of_drift_is_accepted_and_two_are_not() -> None:
    now = datetime(2027, 3, 1, 6, 0, tzinfo=UTC)
    step = int(now.timestamp()) // 30
    code = totp.code_at(RFC_SECRET, step)
    for drift in (-30, 0, 30):
        assert totp.matching_step(RFC_SECRET, code, now + timedelta(seconds=drift)) == step
    for drift in (-60, 60):
        assert totp.matching_step(RFC_SECRET, code, now + timedelta(seconds=drift)) is None


def test_new_secret_is_160_random_bits_in_base32() -> None:
    secret = totp.new_secret()
    assert len(secret) == 32
    assert set(secret) <= set("ABCDEFGHIJKLMNOPQRSTUVWXYZ234567")
    assert secret != totp.new_secret()


def test_uri_is_what_authenticator_apps_read() -> None:
    assert totp.uri("ABCD", "maya+ops@example.com") == (
        "otpauth://totp/himalayanstoriestrek:maya%2Bops%40example.com"
        "?secret=ABCD&issuer=himalayanstoriestrek&algorithm=SHA1&digits=6&period=30"
    )


def test_encryption_round_trip_hides_the_value_and_needs_the_key() -> None:
    key = SecretStr(random_fernet_key())
    stored = crypto.encrypt(key, RFC_SECRET)
    assert RFC_SECRET.encode() not in stored
    assert crypto.decrypt(key, stored) == RFC_SECRET
    with pytest.raises(crypto.DecryptionError):
        crypto.decrypt(SecretStr(random_fernet_key()), stored)


def test_an_unusable_key_names_the_setting_but_not_its_value() -> None:
    with pytest.raises(crypto.KeyNotUsableError, match="MFA_ENCRYPTION_KEY") as caught:
        crypto.encrypt(SecretStr("change-me"), RFC_SECRET)
    assert "change-me" not in str(caught.value)
