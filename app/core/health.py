"""Liveness and readiness probes.

`/health/live` only says the process answers. `/health/ready` also checks the
services a request needs, so a load balancer stops sending traffic when they are
down. A failing readiness check answers 503 in the standard error format.
"""

import asyncio
from collections.abc import Awaitable, Callable
from http import HTTPStatus
from typing import Literal

import structlog
from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel

from app.core.db import Database
from app.core.errors import (
    ErrorCode,
    FieldError,
    Problem,
    make_problem,
    problem_response,
    request_id_of,
)

CHECK_TIMEOUT_SECONDS = 2.0

router = APIRouter(prefix="/health", tags=["health"])
logger = structlog.get_logger(__name__)


class HealthStatus(BaseModel):
    status: Literal["ok"]
    checks: dict[str, Literal["ok"]] | None = None


async def _run_check(name: str, check: Callable[[], Awaitable[object]]) -> tuple[str, bool]:
    try:
        async with asyncio.timeout(CHECK_TIMEOUT_SECONDS):
            await check()
    except Exception as exc:  # noqa: BLE001  # any failure means "not ready"
        logger.warning("readiness_check_failed", check=name, error=type(exc).__name__)
        return name, False
    return name, True


@router.get("/live", response_model=HealthStatus, response_model_exclude_none=True)
async def live() -> HealthStatus:
    return HealthStatus(status="ok")


@router.get(
    "/ready",
    response_model=HealthStatus,
    responses={HTTPStatus.SERVICE_UNAVAILABLE.value: {"model": Problem}},
)
async def ready(request: Request) -> HealthStatus | JSONResponse:
    database: Database = request.app.state.db
    redis = request.app.state.redis

    async def redis_ping() -> object:
        return await redis.ping()

    results = await asyncio.gather(
        _run_check("database", database.ping),
        _run_check("redis", redis_ping),
    )
    failed = [
        FieldError(path=name, code="unavailable", message=f"{name} is not answering.")
        for name, ok in results
        if not ok
    ]
    if failed:
        # The contract has no "not ready" code: a down dependency is a server problem.
        problem = make_problem(
            HTTPStatus.SERVICE_UNAVAILABLE,
            ErrorCode.SERVER,
            detail="A required service is down.",
            fields=failed,
        )
        return problem_response(problem, request_id=request_id_of(request))
    return HealthStatus(status="ok", checks={name: "ok" for name, _ in results})
