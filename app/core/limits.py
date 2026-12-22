"""Request body size limit (AC-11, decision D7: 1 MB for JSON).

A large `Content-Length` is refused before the body is read. A body without one
(chunked) is counted while it streams and refused as soon as it passes the limit.
"""

from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.core.errors import ErrorCode, make_problem, problem_response

DEFAULT_MAX_BYTES = 1_048_576


class _TooLargeError(Exception):
    pass


class BodySizeLimitMiddleware:
    def __init__(self, app: ASGIApp, *, max_bytes: int = DEFAULT_MAX_BYTES) -> None:
        self.app = app
        self.max_bytes = max_bytes

    async def _reject(self, scope: Scope, receive: Receive, send: Send) -> None:
        problem = make_problem(413, ErrorCode.PAYLOAD_TOO_LARGE)
        response = problem_response(problem, request_id=scope.get("state", {}).get("request_id"))
        await response(scope, receive, send)

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        for name, value in scope.get("headers", []):
            if name == b"content-length":
                try:
                    declared = int(value)
                except ValueError:
                    declared = self.max_bytes + 1
                if declared > self.max_bytes:
                    await self._reject(scope, receive, send)
                    return

        received = 0
        started = False

        async def counting_receive() -> Message:
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_bytes:
                    raise _TooLargeError
            return message

        async def tracking_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, counting_receive, tracking_send)
        except _TooLargeError:
            if not started:
                await self._reject(scope, receive, send)
