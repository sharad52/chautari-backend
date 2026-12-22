"""The BFF-key guard, the trusted client IP and the body size limit (TB-01, TB-02,
TB-05, TB-06, AC-11)."""

import hmac
from collections.abc import AsyncIterator
from typing import Any

import httpx
import pytest
from fastapi import FastAPI, Request

from app.core.bff import RequestMetaDep
from app.core.config import Settings
from app.core.errors import PROBLEM_CONTENT_TYPE
from app.main import create_app
from tests.helpers import bff_headers, make_settings, random_secret, running_client

ONE_MIB = 1_048_576


def build_app(settings: Settings) -> FastAPI:
    app = create_app(settings)

    @app.get("/api/v1/_probe")
    async def probe(meta: RequestMetaDep) -> dict[str, Any]:
        return {"ip": meta.client_ip, "ua": meta.user_agent}

    @app.post("/api/v1/_echo")
    async def echo(request: Request) -> dict[str, int]:
        return {"n": len(await request.body())}

    return app


@pytest.fixture
def settings() -> Settings:
    return make_settings()


@pytest.fixture
async def client(settings: Settings) -> AsyncIterator[httpx.AsyncClient]:
    async with running_client(build_app(settings)) as c:
        yield c


def assert_unauthorized(response: httpx.Response) -> None:
    assert response.status_code == 401
    assert response.headers["content-type"] == PROBLEM_CONTENT_TYPE
    assert response.json()["code"] == "unauthorized"
    assert response.headers["x-request-id"]


async def test_missing_bff_key_is_401_problem(client: httpx.AsyncClient) -> None:
    assert_unauthorized(await client.get("/api/v1/_probe"))


async def test_wrong_bff_key_is_401(client: httpx.AsyncClient, settings: Settings) -> None:
    wrong = random_secret()
    assert len(wrong) == len(settings.frontend_service_token.get_secret_value())
    assert_unauthorized(await client.get("/api/v1/_probe", headers={"X-BFF-Key": wrong}))


async def test_unknown_api_path_without_key_is_401_not_404(client: httpx.AsyncClient) -> None:
    assert_unauthorized(await client.get("/api/v1/nope"))


async def test_correct_key_reaches_the_route(client: httpx.AsyncClient, settings: Settings) -> None:
    response = await client.get("/api/v1/_probe", headers=bff_headers(settings))
    assert response.status_code == 200


async def test_health_needs_no_key(client: httpx.AsyncClient) -> None:
    assert (await client.get("/health/live")).status_code == 200


async def test_webhook_prefix_is_exempt(client: httpx.AsyncClient) -> None:
    response = await client.post("/api/v1/payments/webhooks/mock", json={})
    assert response.status_code == 404


async def test_client_ip_header_trusted_with_key(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    headers = {**bff_headers(settings), "X-Client-IP": "203.0.113.9", "User-Agent": "UA/1"}
    body = (await client.get("/api/v1/_probe", headers=headers)).json()
    assert body == {"ip": "203.0.113.9", "ua": "UA/1"}


async def test_malformed_client_ip_falls_back_to_peer(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    headers = {**bff_headers(settings), "X-Client-IP": "not-an-ip"}
    body = (await client.get("/api/v1/_probe", headers=headers)).json()
    assert body["ip"] == "127.0.0.1"


async def test_user_agent_cut_to_200_characters(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    headers = {**bff_headers(settings), "User-Agent": "x" * 500}
    body = (await client.get("/api/v1/_probe", headers=headers)).json()
    assert body["ua"] == "x" * 200


async def test_bff_key_compared_in_constant_time(
    client: httpx.AsyncClient, settings: Settings, monkeypatch: pytest.MonkeyPatch
) -> None:
    calls: list[tuple[bytes, bytes]] = []
    original = hmac.compare_digest

    def spy(a: bytes, b: bytes) -> bool:
        calls.append((a, b))
        return original(a, b)

    monkeypatch.setattr("app.core.bff.hmac.compare_digest", spy)
    await client.get("/api/v1/_probe", headers=bff_headers(settings))
    assert len(calls) == 1


async def test_body_over_1_mib_is_413(client: httpx.AsyncClient, settings: Settings) -> None:
    response = await client.post(
        "/api/v1/_echo", content=b"x" * (ONE_MIB + 1), headers=bff_headers(settings)
    )
    assert response.status_code == 413
    assert response.json()["code"] == "payload_too_large"


async def test_body_at_1_mib_is_accepted(client: httpx.AsyncClient, settings: Settings) -> None:
    response = await client.post(
        "/api/v1/_echo", content=b"x" * ONE_MIB, headers=bff_headers(settings)
    )
    assert response.json() == {"n": ONE_MIB}


async def test_chunked_body_over_limit_is_413(
    client: httpx.AsyncClient, settings: Settings
) -> None:
    async def chunks() -> AsyncIterator[bytes]:
        for _ in range(5):
            yield b"x" * (ONE_MIB // 4)

    response = await client.post("/api/v1/_echo", content=chunks(), headers=bff_headers(settings))
    assert response.status_code == 413
    assert response.json()["code"] == "payload_too_large"
