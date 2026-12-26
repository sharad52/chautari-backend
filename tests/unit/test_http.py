"""The error format, request IDs, docs switch and probes, without real services."""

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from pydantic import BaseModel, ConfigDict, Field

from app.core.config import Settings
from app.core.errors import (
    PROBLEM_CONTENT_TYPE,
    PROBLEM_TYPE_BASE,
    TITLES,
    AppError,
    ConflictError,
    ErrorCode,
    FieldError,
    NotFoundError,
    RateLimitedError,
)
from app.core.ids import is_uuid7
from app.main import API_PREFIX, create_app
from tests.helpers import bff_headers, make_settings, production_settings, running_client

PROBLEM_KEYS = {
    "type", "title", "status", "code", "detail", "fields",
    "requestId", "retryAfter", "captchaRequired", "current",
}  # fmt: skip


class Contact(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str
    email: str = Field(pattern=r"^[^@\s]+@[^@\s]+$")


class BookingIn(BaseModel):
    model_config = ConfigDict(extra="forbid")
    people: int
    contact: Contact


def build_test_app(settings: Settings | None = None) -> FastAPI:
    app = create_app(settings or make_settings())

    @app.get("/_test/conflict")
    async def conflict() -> None:
        raise ConflictError("Departure 2027-04-02 has no seats left.", code=ErrorCode.SOLD_OUT)

    @app.get("/_test/version")
    async def version() -> None:
        raise ConflictError(code=ErrorCode.VERSION_CONFLICT, current={"id": "x", "version": 4})

    @app.get("/_test/limited")
    async def limited() -> None:
        raise RateLimitedError(retry_after=30, captcha_required=True)

    @app.get("/_test/missing")
    async def missing() -> None:
        raise NotFoundError

    @app.get("/_test/boom")
    async def boom() -> None:
        raise RuntimeError("cannot connect to postgresql://app:hunter2@db:5432/chautari")

    @app.post("/_test/bookings")
    async def create_booking(body: BookingIn) -> BookingIn:
        return body

    @app.get("/_test/fields")
    async def with_fields() -> None:
        raise AppError(fields=[FieldError(path="days.2.altitudeM", code="too_high", message="!")])

    return app


@pytest.fixture
async def client() -> AsyncIterator[httpx.AsyncClient]:
    async with running_client(build_test_app()) as c:
        yield c


def assert_problem(response: httpx.Response, status: int, code: ErrorCode) -> dict[str, Any]:
    """The response is a contract-shaped problem with this status and code."""
    assert response.status_code == status
    assert response.headers["content-type"] == PROBLEM_CONTENT_TYPE
    body: dict[str, Any] = response.json()
    assert set(body) <= PROBLEM_KEYS
    assert body["type"] == f"{PROBLEM_TYPE_BASE}{code.value}"
    assert body["title"] == TITLES[code]
    assert body["status"] == status
    assert body["code"] == code.value
    assert body["requestId"] == response.headers["X-Request-ID"]
    return body


async def test_app_error_uses_the_problem_shape(client: httpx.AsyncClient) -> None:
    body = assert_problem(await client.get("/_test/conflict"), 409, ErrorCode.SOLD_OUT)
    assert body["detail"] == "Departure 2027-04-02 has no seats left."
    assert "fields" not in body


async def test_version_conflict_returns_the_current_item(client: httpx.AsyncClient) -> None:
    body = assert_problem(await client.get("/_test/version"), 409, ErrorCode.VERSION_CONFLICT)
    assert body["current"] == {"id": "x", "version": 4}


async def test_rate_limited_sets_retry_after_header_and_field(client: httpx.AsyncClient) -> None:
    response = await client.get("/_test/limited")
    body = assert_problem(response, 429, ErrorCode.RATE_LIMITED)
    assert response.headers["Retry-After"] == "30"
    assert body["retryAfter"] == 30
    assert body["captchaRequired"] is True


async def test_not_found_error(client: httpx.AsyncClient) -> None:
    body = assert_problem(await client.get("/_test/missing"), 404, ErrorCode.NOT_FOUND)
    assert "detail" not in body


async def test_field_errors_are_a_list_of_path_code_message(client: httpx.AsyncClient) -> None:
    body = assert_problem(await client.get("/_test/fields"), 422, ErrorCode.VALIDATION)
    assert body["fields"] == [{"path": "days.2.altitudeM", "code": "too_high", "message": "!"}]


async def test_unknown_route_is_404_problem(client: httpx.AsyncClient) -> None:
    assert_problem(await client.get("/nope"), 404, ErrorCode.NOT_FOUND)


async def test_wrong_method_is_405_with_a_contract_code(client: httpx.AsyncClient) -> None:
    response = await client.delete("/health/live")
    assert_problem(response, 405, ErrorCode.NOT_FOUND)
    assert response.headers["Allow"] == "GET"


async def test_validation_errors_name_each_field_without_echoing_input(
    client: httpx.AsyncClient,
) -> None:
    response = await client.post(
        "/_test/bookings",
        json={
            "people": "many",
            "contact": {"name": "A", "email": "secret-not-an-email"},
            "role": "superadmin",
        },
    )
    body = assert_problem(response, 422, ErrorCode.VALIDATION)
    by_path = {f["path"]: f for f in body["fields"]}
    assert set(by_path) == {"people", "contact.email", "role"}
    assert by_path["people"]["code"] == "int_parsing"
    assert by_path["role"]["code"] == "extra_forbidden"
    assert all(f["message"] for f in body["fields"])
    assert "secret-not-an-email" not in response.text


async def test_malformed_json_is_a_validation_problem(client: httpx.AsyncClient) -> None:
    response = await client.post(
        "/_test/bookings", content=b"{not json", headers={"Content-Type": "application/json"}
    )
    assert_problem(response, 422, ErrorCode.VALIDATION)


async def test_unexpected_error_hides_details_and_scrubs_the_logged_traceback(
    capsys: pytest.CaptureFixture[str],
) -> None:
    # Build the app inside the test, after capsys has replaced stdout, so logs land here.
    async with running_client(build_test_app()) as client:
        response = await client.get("/_test/boom")
    body = assert_problem(response, 500, ErrorCode.SERVER)
    assert "hunter2" not in response.text
    assert "RuntimeError" not in response.text
    assert "detail" not in body

    logs = capsys.readouterr().out
    error_line = next(json.loads(line) for line in logs.splitlines() if "unhandled_error" in line)
    assert error_line["request_id"] == body["requestId"]
    assert "RuntimeError" in error_line["exception"]
    assert "hunter2" not in logs


async def test_request_id_is_generated_when_absent(client: httpx.AsyncClient) -> None:
    response = await client.get("/health/live")
    assert is_uuid7(response.headers["X-Request-ID"])


async def test_valid_incoming_request_id_is_kept(client: httpx.AsyncClient) -> None:
    # The Next.js server sends `x-request-id` (lower case); headers are case-insensitive.
    response = await client.get("/health/live", headers={"x-request-id": "abc-123.DEF_4"})
    assert response.headers["X-Request-ID"] == "abc-123.DEF_4"


@pytest.mark.parametrize("bad_id", ["has space", "x" * 129, "line\\nbreak", 'quote"s', "<script>"])
async def test_unsafe_incoming_request_id_is_replaced(
    client: httpx.AsyncClient, bad_id: str
) -> None:
    response = await client.get("/health/live", headers={"X-Request-ID": bad_id})
    assert response.headers["X-Request-ID"] != bad_id
    assert is_uuid7(response.headers["X-Request-ID"])


async def test_health_live(client: httpx.AsyncClient) -> None:
    response = await client.get("/health/live")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}


async def test_health_ready_reports_each_failed_service(client: httpx.AsyncClient) -> None:
    body = assert_problem(await client.get("/health/ready"), 503, ErrorCode.SERVER)
    assert [(f["path"], f["code"]) for f in body["fields"]] == [
        ("database", "unavailable"),
        ("redis", "unavailable"),
    ]


async def test_unknown_api_path_with_bff_key_is_404() -> None:
    settings = make_settings()
    async with running_client(build_test_app(settings)) as client:
        response = await client.get(f"{API_PREFIX}/anything", headers=bff_headers(settings))
    assert API_PREFIX == "/api/v1"
    assert_problem(response, 404, ErrorCode.NOT_FOUND)


@pytest.mark.parametrize("path", ["/health/live", "/_test/missing", "/_test/boom"])
async def test_security_headers_on_every_response(client: httpx.AsyncClient, path: str) -> None:
    response = await client.get(path)
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["cache-control"] == "no-store"


@pytest.mark.parametrize("path", ["/docs", "/redoc", "/openapi.json"])
async def test_docs_are_disabled_in_production(path: str, monkeypatch: pytest.MonkeyPatch) -> None:
    # Production does not start before a real payment provider is chosen and written.
    monkeypatch.setattr("app.main.build_provider", lambda settings, clock: None)
    settings = production_settings()
    async with running_client(create_app(settings)) as c:
        response = await c.get(path)
    assert response.status_code == 404


@pytest.mark.parametrize("env", ["development", "test", "staging"])
async def test_docs_are_enabled_outside_production(env: str) -> None:
    async with running_client(create_app(make_settings(app_env=env))) as c:
        assert (await c.get("/openapi.json")).status_code == 200
        assert (await c.get("/docs")).status_code == 200


async def test_no_cors_headers_because_the_browser_never_calls_the_api(
    client: httpx.AsyncClient,
) -> None:
    response = await client.options(
        "/health/live",
        headers={"Origin": "https://evil.example", "Access-Control-Request-Method": "GET"},
    )
    assert "access-control-allow-origin" not in response.headers
