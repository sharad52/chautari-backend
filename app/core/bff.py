"""The backend-for-frontend guard (TB-01, TB-02, TB-05, TB-06).

Only the Next.js server calls the versioned API. Every request under `/api/v1`
must carry the shared `X-BFF-Key`; anything else gets 401 before routing, body
parsing or a database query, so unknown paths are not even revealed as 404.
Provider webhooks are exempt: providers sign their own calls.

With a valid key, `X-Client-IP` names the visitor's address (used for rate
limits). Without one the header is never read.
"""

import hmac
import ipaddress
from dataclasses import dataclass
from typing import Annotated

import structlog
from fastapi import Depends, Request
from pydantic import SecretStr
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.errors import ErrorCode, make_problem, problem_response

BFF_KEY_HEADER = b"x-bff-key"
CLIENT_IP_HEADER = b"x-client-ip"
MAX_USER_AGENT = 200

logger = structlog.get_logger(__name__)


def _header(scope: Scope, name: bytes) -> bytes | None:
    for key, value in scope.get("headers", []):
        if key == name:
            return bytes(value)
    return None


def _peer_ip(scope: Scope) -> str:
    client = scope.get("client")
    return str(client[0]) if client else "0.0.0.0"  # noqa: S104  # placeholder, never bound


def _forwarded_ip(scope: Scope) -> str | None:
    raw = _header(scope, CLIENT_IP_HEADER)
    if raw is None:
        return None
    try:
        return str(ipaddress.ip_address(raw.decode("latin-1").strip()))
    except ValueError:
        logger.warning("client_ip_invalid")
        return None


class BffGuardMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        *,
        token: SecretStr,
        prefix: str = "/api/v1",
        exempt_prefixes: tuple[str, ...] = ("/api/v1/payments/webhooks/",),
    ) -> None:
        self.app = app
        self._token = token.get_secret_value().encode()
        self._prefix = prefix
        self._exempt = exempt_prefixes

    def _guarded(self, path: str) -> bool:
        under_api = path == self._prefix or path.startswith(self._prefix + "/")
        return under_api and not path.startswith(self._exempt)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or not self._guarded(scope["path"]):
            await self.app(scope, receive, send)
            return

        presented = _header(scope, BFF_KEY_HEADER) or b""
        # An empty configured token never matches (development without a token set).
        if not self._token or not hmac.compare_digest(presented, self._token):
            state = scope.get("state", {})
            problem = make_problem(401, ErrorCode.UNAUTHORIZED)
            response = problem_response(problem, request_id=state.get("request_id"))
            await response(scope, receive, send)
            return

        scope.setdefault("state", {})["client_ip"] = _forwarded_ip(scope) or _peer_ip(scope)
        await self.app(scope, receive, send)


@dataclass(frozen=True)
class RequestMeta:
    """Who is calling, as far as rate limits and session records need to know."""

    client_ip: str
    user_agent: str | None


def request_meta(request: Request) -> RequestMeta:
    client_ip = getattr(request.state, "client_ip", None) or _peer_ip(request.scope)
    user_agent = request.headers.get("user-agent")
    return RequestMeta(
        client_ip=client_ip,
        user_agent=user_agent[:MAX_USER_AGENT] if user_agent else None,
    )


RequestMetaDep = Annotated[RequestMeta, Depends(request_meta)]
