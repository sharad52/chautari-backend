"""Request ID and request logging, as plain ASGI middleware.

Plain ASGI (not `BaseHTTPMiddleware`) keeps the structlog context variables in the
same task as the endpoint, so every log line of a request carries its ID.
"""

import re
import time
from http import HTTPStatus

import structlog
from starlette.datastructures import MutableHeaders
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.errors import problem_response, server_problem
from app.core.ids import new_id
from app.core.logging import bind_context, clear_context

REQUEST_ID_HEADER = "X-Request-ID"
# On every response (TB-10): API answers are never sniffed, framed or cached.
SECURITY_HEADERS = {
    "X-Content-Type-Options": "nosniff",
    "X-Frame-Options": "DENY",
    "Cache-Control": "no-store",
}
# Accept a caller's ID only if it is short and plain, so it is safe in logs.
_VALID_REQUEST_ID = re.compile(r"^[A-Za-z0-9._-]{1,128}$")

logger = structlog.get_logger("app.request")


def _incoming_request_id(scope: Scope) -> str | None:
    wanted = REQUEST_ID_HEADER.lower().encode()
    for name, value in scope.get("headers", []):
        if name == wanted:
            candidate = value.decode("latin-1")
            return candidate if _VALID_REQUEST_ID.match(candidate) else None
    return None


class RequestContextMiddleware:
    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = _incoming_request_id(scope) or str(new_id())
        scope.setdefault("state", {})["request_id"] = request_id
        clear_context()
        bind_context(request_id=request_id)

        status_code = HTTPStatus.INTERNAL_SERVER_ERROR.value
        response_started = False
        started = time.perf_counter()

        async def send_with_request_id(message: Message) -> None:
            nonlocal status_code, response_started
            if message["type"] == "http.response.start":
                response_started = True
                status_code = message["status"]
                headers = MutableHeaders(scope=message)
                headers[REQUEST_ID_HEADER] = request_id
                for name, value in SECURITY_HEADERS.items():
                    headers[name] = value
            await send(message)

        try:
            await self.app(scope, receive, send_with_request_id)
        except Exception:
            # Unexpected error: log it with the stack trace, answer with the
            # standard body, and keep the details out of the response.
            logger.exception("unhandled_error", path=scope.get("path"))
            if not response_started:
                response = problem_response(server_problem(), request_id=request_id)
                await response(scope, receive, send_with_request_id)
            status_code = HTTPStatus.INTERNAL_SERVER_ERROR.value
        finally:
            logger.info(
                "request",
                method=scope.get("method"),
                path=scope.get("path"),
                status=status_code,
                duration_ms=round((time.perf_counter() - started) * 1000, 2),
            )
