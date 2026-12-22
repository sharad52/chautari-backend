import json
import logging

import pytest
import structlog

from app.core.logging import REDACTED, bind_context, clear_context, configure_logging, redact


def test_redacts_sensitive_keys_at_any_depth() -> None:
    data = {
        "password": "p",
        "new_password": "p",
        "Authorization": "Bearer abc",
        "nested": {"session_token": "t", "contact": {"email": "a@b.c", "phone": "1"}},
        "items": [{"api_key": "k"}, {"ok": "fine"}],
        "totp_code": "123456",
        "safe": "value",
    }
    result = redact(data)
    assert result["password"] == REDACTED
    assert result["new_password"] == REDACTED
    assert result["Authorization"] == REDACTED
    assert result["nested"]["session_token"] == REDACTED
    assert result["nested"]["contact"]["email"] == REDACTED
    assert result["nested"]["contact"]["phone"] == REDACTED
    assert result["items"][0]["api_key"] == REDACTED
    assert result["items"][1]["ok"] == "fine"
    assert result["totp_code"] == REDACTED
    assert result["safe"] == "value"


def test_bff_key_field_redacted() -> None:
    assert redact({"x_bff_key": "abc", "bff": "abc"}) == {"x_bff_key": REDACTED, "bff": REDACTED}


def test_email_in_free_text_redacted() -> None:
    result = redact("login for Asha.K+trek@Example.co.np failed")
    assert "Asha" not in result
    assert "Example.co.np" not in result
    assert result == f"login for {REDACTED} failed"


def test_redacts_credentials_inside_strings() -> None:
    url = "postgresql+asyncpg://chautari:s3cr3t@db:5432/chautari"
    assert "s3cr3t" not in redact(url)
    assert "chautari:[REDACTED]@db" in redact(url)
    assert "abc.def" not in redact("header was Bearer abc.def")


def test_log_lines_are_json_with_request_id_and_no_secrets(
    capsys: pytest.CaptureFixture[str],
) -> None:
    configure_logging(level="INFO", json=True)
    clear_context()
    bind_context(request_id="req-123")
    try:
        structlog.get_logger("test").info(
            "login_attempt",
            password="hunter2hunter2",
            token="tok_abc",
            dsn="redis://user:pw@host:6379/0",
            account="visible",
        )
        logging.getLogger("stdlib").warning("stdlib line with password=%s", "x")
    finally:
        clear_context()

    lines = [json.loads(line) for line in capsys.readouterr().out.splitlines() if line]
    event = next(line for line in lines if line["event"] == "login_attempt")
    assert event["request_id"] == "req-123"
    assert event["level"] == "info"
    assert event["account"] == "visible"
    assert event["password"] == REDACTED
    assert event["token"] == REDACTED
    assert event["dsn"] == REDACTED
    assert "timestamp" in event
    raw = json.dumps(lines)
    assert "hunter2hunter2" not in raw
    assert "tok_abc" not in raw
    assert any(line["logger"] == "stdlib" for line in lines)
