"""The backend-for-frontend guard (TB-01, TB-02, TB-05, TB-06).

Only the Next.js server calls the versioned API. Every request under `/api/v1`
must carry the shared `X-BFF-Key`; anything else gets 401 before routing, body
parsing or a database query, so unknown paths are not even revealed as 404.
Provider webhooks are exempt: providers sign their own calls.

With a valid key, `X-Client-IP` names the visitor's address (used for rate limits)
and `X-Client-User-Agent` their browser (shown in sessions and new-device emails,
never used for decisions). Without one neither header is read.
"""

import hmac
import ipaddress
from dataclasses import dataclass
from typing import Annotated

import structlog
from fastapi import Depends, Request
from pydantic import SecretStr
from starlette.types import ASGIApp, Receive, Scope, Send

from app.core.errors import ErrorCode, make_problem, problem_response, request_id_of
from app.core.security import client_network

BFF_KEY_HEADER = b"x-bff-key"
CLIENT_IP_HEADER = b"x-client-ip"
CLIENT_USER_AGENT_HEADER = b"x-client-user-agent"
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


def _forwarded_user_agent(scope: Scope) -> str | None:
    """Printable ASCII only, cut to 200 characters. The request's own `User-Agent` is
    the Next.js server, so it is never a fallback."""
    raw = _header(scope, CLIENT_USER_AGENT_HEADER) or b""
    text = "".join(chr(byte) for byte in raw if 0x20 <= byte < 0x7F).strip()
    return text[:MAX_USER_AGENT] or None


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

        state = scope.setdefault("state", {})
        state["client_ip"] = _forwarded_ip(scope) or _peer_ip(scope)
        state["client_user_agent"] = _forwarded_user_agent(scope)
        await self.app(scope, receive, send)


@dataclass(frozen=True)
class RequestMeta:
    """Who is calling, for rate limits, session records and the audit log."""

    client_ip: str
    user_agent: str | None
    request_id: str | None = None

    @property
    def limit_ip(self) -> str:
        """The key for per-IP limits. An IPv6 customer has a whole /64 of addresses."""
        return client_network(self.client_ip)


def request_meta(request: Request) -> RequestMeta:
    client_ip = getattr(request.state, "client_ip", None) or _peer_ip(request.scope)
    user_agent = getattr(request.state, "client_user_agent", None)
    return RequestMeta(client_ip, user_agent, request_id_of(request))


RequestMetaDep = Annotated[RequestMeta, Depends(request_meta)]
