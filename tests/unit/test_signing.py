"""Signatures over the exact bytes of a message, with the time it was sent."""

from datetime import UTC, datetime, timedelta

import pytest

from app.core.signing import is_signed, sign

NOW = datetime(2027, 3, 1, 6, 0, tzinfo=UTC)
SECRET, BODY = "s" * 40, b'{"amount": 1}'


def test_a_signature_is_the_time_and_an_hmac() -> None:
    header = sign(SECRET, BODY, NOW)
    assert header.startswith(f"t={int(NOW.timestamp())},v1=")
    assert len(header.split("v1=")[1]) == 64
    assert is_signed(SECRET, header, BODY, NOW)


@pytest.mark.parametrize("minutes", [-5, 5])
def test_five_minutes_of_difference_are_fine(minutes: int) -> None:
    header = sign(SECRET, BODY, NOW)
    assert is_signed(SECRET, header, BODY, NOW + timedelta(minutes=minutes))
    further = timedelta(minutes=minutes, seconds=1 if minutes > 0 else -1)
    assert not is_signed(SECRET, header, BODY, NOW + further)


@pytest.mark.parametrize(
    "header",
    [
        None,
        "",
        "v1=",
        "t=1",
        "t=x,v1=y",
        "t=1799999999999999999999,v1=00",
        "t=١٢٣,v1=00",
        f"t={int(NOW.timestamp())},v1=é",
        f"t={int(NOW.timestamp())},v1={'0' * 64}",
    ],
)
def test_anything_else_is_not_signed(header: str | None) -> None:
    assert not is_signed(SECRET, header, BODY, NOW)


def test_the_secret_the_body_and_the_time_all_count() -> None:
    header = sign(SECRET, BODY, NOW)
    assert not is_signed("t" * 40, header, BODY, NOW)
    assert not is_signed(SECRET, header, BODY + b" ", NOW)
    later = header.replace(str(int(NOW.timestamp())), str(int(NOW.timestamp()) + 1))
    assert not is_signed(SECRET, later, BODY, NOW)


def test_an_empty_secret_signs_nothing() -> None:
    assert not is_signed("", sign("", BODY, NOW), BODY, NOW)
