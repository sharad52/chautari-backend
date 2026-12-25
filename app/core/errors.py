"""One error format for every response: RFC 9457 problem details.

Matches the `Problem` and `FieldError` schemas in `docs/api/openapi.yaml`:

    Content-Type: application/problem+json
    {"type": URI, "title": str, "status": int, "code": ErrorCode, "detail"?: str,
     "fields"?: [{"path": str, "code": str, "message": str}], "requestId": str,
     "retryAfter"?: int, "captchaRequired"?: bool, "current"?: object}

`code` is stable and meant for programs; `title` is the fixed summary for that
code; `detail` explains this occurrence. `requestId` matches the `X-Request-ID`
header and the logs. Raise `AppError` (or a subclass) in application code; the
handlers here turn validation errors, HTTP errors and unexpected exceptions into
the same shape. A test keeps `ErrorCode` in step with the contract.
"""

from collections.abc import Mapping, Sequence
from enum import StrEnum
from http import HTTPStatus
from typing import Any, ClassVar

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field
from starlette.exceptions import HTTPException as StarletteHTTPException

PROBLEM_CONTENT_TYPE = "application/problem+json"
PROBLEM_TYPE_BASE = "https://errors.himalayanstoriestrek/"


class ErrorCode(StrEnum):
    """Every `code` the contract allows (Problem.code in docs/api/openapi.yaml)."""

    UNAUTHORIZED = "unauthorized"
    INVALID_CREDENTIALS = "invalid_credentials"
    INVALID_MFA_CODE = "invalid_mfa_code"
    SESSION_EXPIRED = "session_expired"
    REAUTH_REQUIRED = "reauth_required"
    FORBIDDEN = "forbidden"
    NOT_FOUND = "not_found"
    VALIDATION = "validation"
    UNPUBLISHED_DEPENDENCY = "unpublished_dependency"
    VERSION_CONFLICT = "version_conflict"
    IN_USE = "in_use"
    SLUG_TAKEN = "slug_taken"
    SOLD_OUT = "sold_out"
    NOT_ENOUGH_SEATS = "not_enough_seats"
    QUOTE_EXPIRED = "quote_expired"
    DEPARTURE_CANCELLED = "departure_cancelled"
    INVALID_STATE = "invalid_state"
    IDEMPOTENCY_MISMATCH = "idempotency_mismatch"
    RATE_LIMITED = "rate_limited"
    PAYLOAD_TOO_LARGE = "payload_too_large"
    SERVER = "server"


TITLES: dict[ErrorCode, str] = {
    ErrorCode.UNAUTHORIZED: "Not signed in.",
    ErrorCode.INVALID_CREDENTIALS: "Email or password is wrong.",
    ErrorCode.INVALID_MFA_CODE: "The code is wrong or expired.",
    ErrorCode.SESSION_EXPIRED: "The session has expired.",
    ErrorCode.REAUTH_REQUIRED: "Confirm your password to continue.",
    ErrorCode.FORBIDDEN: "Not allowed.",
    ErrorCode.NOT_FOUND: "Not found.",
    ErrorCode.VALIDATION: "Invalid input.",
    ErrorCode.UNPUBLISHED_DEPENDENCY: "It refers to content that is not published.",
    ErrorCode.VERSION_CONFLICT: "Someone else changed this in the meantime.",
    ErrorCode.IN_USE: "It is still in use.",
    ErrorCode.SLUG_TAKEN: "That slug is already taken.",
    ErrorCode.SOLD_OUT: "This departure is sold out.",
    ErrorCode.NOT_ENOUGH_SEATS: "Not enough seats left.",
    ErrorCode.QUOTE_EXPIRED: "The quote has expired.",
    ErrorCode.DEPARTURE_CANCELLED: "This departure is cancelled.",
    ErrorCode.INVALID_STATE: "Not possible in the current state.",
    ErrorCode.IDEMPOTENCY_MISMATCH: "This request was already used for something else.",
    ErrorCode.RATE_LIMITED: "Too many requests.",
    ErrorCode.PAYLOAD_TOO_LARGE: "The upload is too large.",
    ErrorCode.SERVER: "Something went wrong on our side.",
}


class FieldError(BaseModel):
    path: str
    code: str
    message: str


class Problem(BaseModel):
    model_config = ConfigDict(populate_by_name=True)

    type: str
    title: str
    status: int
    code: ErrorCode
    detail: str | None = None
    fields: list[FieldError] | None = None
    request_id: str | None = Field(default=None, alias="requestId")
    retry_after: int | None = Field(default=None, alias="retryAfter", ge=1)
    captcha_required: bool | None = Field(default=None, alias="captchaRequired")
    current: Any | None = None


def make_problem(
    status: int,
    code: ErrorCode,
    *,
    detail: str | None = None,
    fields: Sequence[FieldError] | None = None,
) -> Problem:
    return Problem(
        type=f"{PROBLEM_TYPE_BASE}{code.value}",
        title=TITLES[code],
        status=status,
        code=code,
        detail=detail,
        fields=list(fields) if fields else None,
    )


class AppError(Exception):
    """An error the client is meant to see. Subclass it for each domain error."""

    status_code: ClassVar[int] = HTTPStatus.UNPROCESSABLE_CONTENT
    code: ClassVar[ErrorCode] = ErrorCode.VALIDATION

    def __init__(  # noqa: PLR0913  # one keyword per optional Problem field
        self,
        detail: str | None = None,
        *,
        fields: Sequence[FieldError] | None = None,
        status_code: int | None = None,
        code: ErrorCode | None = None,
        retry_after: int | None = None,
        captcha_required: bool | None = None,
        current: Any | None = None,
    ) -> None:
        self.error_code = code or self.code
        self.status = status_code or self.status_code
        self.detail = detail
        super().__init__(detail or TITLES[self.error_code])
        self.fields = list(fields) if fields else None
        self.retry_after = retry_after
        self.captcha_required = captcha_required
        self.current = current

    def to_problem(self) -> Problem:
        problem = make_problem(self.status, self.error_code, detail=self.detail, fields=self.fields)
        return problem.model_copy(
            update={
                "retry_after": self.retry_after,
                "captcha_required": self.captcha_required,
                "current": self.current,
            }
        )


class UnauthorizedError(AppError):
    """401. `unauthorized` by default; pass `session_expired` or `invalid_credentials`."""

    status_code = HTTPStatus.UNAUTHORIZED
    code = ErrorCode.UNAUTHORIZED


class ForbiddenError(AppError):
    """403: signed in, but with the wrong kind of account or token."""

    status_code = HTTPStatus.FORBIDDEN
    code = ErrorCode.FORBIDDEN


class NotFoundError(AppError):
    status_code = HTTPStatus.NOT_FOUND
    code = ErrorCode.NOT_FOUND


class ValidationFailedError(AppError):
    status_code = HTTPStatus.UNPROCESSABLE_CONTENT
    code = ErrorCode.VALIDATION


class ConflictError(AppError):
    """409. Pass the domain code, for example `ConflictError(code=ErrorCode.SOLD_OUT)`."""

    status_code = HTTPStatus.CONFLICT
    code = ErrorCode.INVALID_STATE


class RateLimitedError(AppError):
    """429. Always pass `retry_after`; it also becomes the `Retry-After` header."""

    status_code = HTTPStatus.TOO_MANY_REQUESTS
    code = ErrorCode.RATE_LIMITED


# Statuses Starlette raises itself, mapped to the contract's codes. 400 (unreadable
# body) and 415 count as validation; 405 means "no such method on this path".
_HTTP_CODES: dict[int, ErrorCode] = {
    HTTPStatus.BAD_REQUEST: ErrorCode.VALIDATION,
    HTTPStatus.UNAUTHORIZED: ErrorCode.UNAUTHORIZED,
    HTTPStatus.FORBIDDEN: ErrorCode.FORBIDDEN,
    HTTPStatus.NOT_FOUND: ErrorCode.NOT_FOUND,
    HTTPStatus.METHOD_NOT_ALLOWED: ErrorCode.NOT_FOUND,
    HTTPStatus.CONFLICT: ErrorCode.INVALID_STATE,
    HTTPStatus.REQUEST_ENTITY_TOO_LARGE: ErrorCode.PAYLOAD_TOO_LARGE,
    HTTPStatus.UNSUPPORTED_MEDIA_TYPE: ErrorCode.VALIDATION,
    HTTPStatus.UNPROCESSABLE_CONTENT: ErrorCode.VALIDATION,
    HTTPStatus.TOO_MANY_REQUESTS: ErrorCode.RATE_LIMITED,
}


def request_id_of(request: Request) -> str | None:
    value = getattr(request.state, "request_id", None)
    return value if isinstance(value, str) else None


def problem_response(
    problem: Problem,
    *,
    request_id: str | None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    problem = problem.model_copy(update={"request_id": request_id})
    all_headers = dict(headers or {})
    if problem.retry_after is not None:
        all_headers["Retry-After"] = str(problem.retry_after)
    return JSONResponse(
        status_code=problem.status,
        content=problem.model_dump(mode="json", by_alias=True, exclude_none=True),
        headers=all_headers or None,
        media_type=PROBLEM_CONTENT_TYPE,
    )


def server_problem(status: int = HTTPStatus.INTERNAL_SERVER_ERROR) -> Problem:
    return make_problem(status, ErrorCode.SERVER)


def _field_path(loc: Sequence[Any]) -> str:
    parts = [str(p) for p in loc]
    if parts and parts[0] in {"body", "query", "path", "header", "cookie"}:
        parts = parts[1:]
    return ".".join(parts) or "_"


def validation_fields(errors: Sequence[Any]) -> list[FieldError]:
    """Pydantic errors as `FieldError`s, first error per path.

    Only pydantic's message and error type are kept, never the submitted value,
    so a password typed into the wrong field is not echoed back.
    """
    seen: dict[str, FieldError] = {}
    for error in errors:
        path = _field_path(error.get("loc", ()))
        if path not in seen:
            seen[path] = FieldError(
                path=path,
                code=str(error.get("type", "invalid")),
                message=str(error.get("msg", "Invalid value.")),
            )
    return list(seen.values())


async def _app_error_handler(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, AppError):  # pragma: no cover  # registered for AppError only
        raise exc
    return problem_response(exc.to_problem(), request_id=request_id_of(request))


async def _validation_handler(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, RequestValidationError):  # pragma: no cover
        raise exc
    problem = make_problem(
        HTTPStatus.UNPROCESSABLE_CONTENT,
        ErrorCode.VALIDATION,
        fields=validation_fields(exc.errors()),
    )
    return problem_response(problem, request_id=request_id_of(request))


async def _http_error_handler(request: Request, exc: Exception) -> JSONResponse:
    if not isinstance(exc, StarletteHTTPException):  # pragma: no cover
        raise exc
    status = exc.status_code
    if status >= HTTPStatus.INTERNAL_SERVER_ERROR:
        problem = server_problem(status)
    else:
        problem = make_problem(status, _HTTP_CODES.get(status, ErrorCode.VALIDATION))
    return problem_response(problem, request_id=request_id_of(request), headers=exc.headers)


def register_error_handlers(app: FastAPI) -> None:
    app.add_exception_handler(AppError, _app_error_handler)
    app.add_exception_handler(RequestValidationError, _validation_handler)
    app.add_exception_handler(StarletteHTTPException, _http_error_handler)
