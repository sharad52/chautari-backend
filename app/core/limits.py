"""Request body size limit (AC-11, decision D7: 1 MB for JSON).

A large `Content-Length` is refused before the body is read. A body without one
(chunked) is counted while it streams and refused as soon as it passes the limit.
Single routes, such as the image upload, may take more.
"""

from collections.abc import Mapping
from contextlib import suppress

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.errors import ErrorCode, make_problem, problem_response

DEFAULT_MAX_BYTES = 1_048_576


class _TooLargeError(Exception):
    pass


class BodySizeLimitMiddleware:
    def __init__(
        self,
        app: ASGIApp,
        *,
        max_bytes: int = DEFAULT_MAX_BYTES,
        larger: Mapping[tuple[str, str], int] | None = None,
    ) -> None:
        self.app = app
        self.max_bytes = max_bytes
        self.larger = larger or {}

    async def _reject(self, scope: Scope, receive: Receive, send: Send) -> None:
        problem = make_problem(413, ErrorCode.PAYLOAD_TOO_LARGE)
        response = problem_response(problem, request_id=scope.get("state", {}).get("request_id"))
        await response(scope, receive, send)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        limit = self.larger.get((scope["method"], scope["path"]), self.max_bytes)
        for name, value in scope.get("headers", []):
            if name == b"content-length":
                try:
                    declared = int(value)
                except ValueError:
                    declared = limit + 1
                if declared > limit:
                    await self._reject(scope, receive, send)
                    return

        received = 0
        started = False

        async def counting_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > limit:
                    raise _TooLargeError
            return message

        async def tracking_send(message: Message) -> None:
            nonlocal started
            if received > limit and not started:
                return  # the app took the refusal for a broken body: ours goes out instead
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        with suppress(_TooLargeError):
            await self.app(scope, counting_receive, tracking_send)
        if received > limit and not started:
            await self._reject(scope, receive, send)
