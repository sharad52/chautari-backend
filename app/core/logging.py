"""Structured logging.

structlog handles our own logs, and the standard library loggers (Uvicorn,
SQLAlchemy, SAQ) are routed through the same processors, so every line has the
same shape: JSON outside development, readable console output in development.
Each line carries the request ID from the context, and sensitive values are
redacted before rendering.
"""

import logging
import re
import sys
from collections.abc import Mapping, MutableMapping
from typing import Any

import structlog
from structlog.types import EventDict, Processor, WrappedLogger

REDACTED = "[REDACTED]"

_SENSITIVE_KEY = re.compile(
    r"pass(word|wd)?|secret|token|bff|authori[sz]ation|cookie|api[-_]?key|credential|"
    r"private[-_]?key|session|e[-_]?mail|phone|dsn|totp|mfa[-_]?code|recovery[-_]?codes?|"
    r"card[-_]?number|cvv|cvc",
    re.IGNORECASE,
)
# scheme://user:password@host  ->  scheme://user:[REDACTED]@host
_URL_CREDENTIALS = re.compile(r"(?P<prefix>[a-z][a-z0-9+.-]*://[^:/@\s]+:)[^@\s]+(?=@)", re.I)
_BEARER = re.compile(r"(?P<prefix>\bbearer\s+)[a-z0-9._~+/=-]+", re.IGNORECASE)
_EMAIL = re.compile(r"[a-z0-9.!#$%&'*+/=?^_`{|}~-]+@[a-z0-9-]+(?:\.[a-z0-9-]+)+", re.IGNORECASE)

# PostgreSQL quotes the row or key that broke a constraint. It ends where SQLAlchemy or
# the next traceback begins, not at the line break: a value may contain one.
_DATABASE_DETAIL = re.compile(
    r"(?P<prefix>\bDETAIL:).*?(?=\n\[SQL|\n+(?:The above|During handling|Traceback)|\Z)",
    re.DOTALL,
)


def _redact_string(value: str) -> str:
    value = _DATABASE_DETAIL.sub(rf"\g<prefix> {REDACTED}", value)
    value = _URL_CREDENTIALS.sub(rf"\g<prefix>{REDACTED}", value)
    value = _BEARER.sub(rf"\g<prefix>{REDACTED}", value)
    return _EMAIL.sub(REDACTED, value)


def redact(value: Any, key: str | None = None) -> Any:
    """Return `value` with sensitive entries replaced, walking dicts and lists."""
    if key is not None and _SENSITIVE_KEY.search(key):
        return REDACTED
    if isinstance(value, Mapping):
        return {k: redact(v, str(k)) for k, v in value.items()}
    if isinstance(value, list | tuple | set):
        return [redact(v) for v in value]
    if isinstance(value, str):
        return _redact_string(value)
    return value


def redact_processor(_logger: WrappedLogger, _method: str, event_dict: EventDict) -> EventDict:
    """structlog processor: redact every field except the log level and timestamp."""
    keep = {"level", "timestamp", "logger", "request_id"}
    for key, value in list(event_dict.items()):
        if key in keep:
            continue
        event_dict[key] = _redact_string(value) if key == "event" else redact(value, key)
    return event_dict


def _drop_color_message(_logger: WrappedLogger, _method: str, event_dict: EventDict) -> EventDict:
    # Uvicorn adds a duplicate, ANSI-colored copy of the message.
    event_dict.pop("color_message", None)
    return event_dict


def configure_logging(*, level: str = "INFO", json: bool = True) -> None:
    """Configure structlog and the standard library logging. Safe to call again."""
    shared: list[Processor] = [
        structlog.contextvars.merge_contextvars,
        structlog.stdlib.add_log_level,
        structlog.stdlib.add_logger_name,
        structlog.stdlib.ExtraAdder(),
        structlog.processors.TimeStamper(fmt="iso", utc=True),
        _drop_color_message,
        # Render tracebacks to text before redaction, so they are scrubbed too. Never with
        # local variables, which hold passwords and tokens.
        structlog.processors.format_exc_info,
        redact_processor,
    ]
    renderer: Processor = (
        structlog.processors.JSONRenderer()
        if json
        else structlog.dev.ConsoleRenderer(
            colors=sys.stderr.isatty(), exception_formatter=structlog.dev.plain_traceback
        )
    )

    structlog.configure(
        processors=[
            *shared,
            structlog.processors.StackInfoRenderer(),
            structlog.stdlib.ProcessorFormatter.wrap_for_formatter,
        ],
        logger_factory=structlog.stdlib.LoggerFactory(),
        wrapper_class=structlog.stdlib.BoundLogger,
        cache_logger_on_first_use=True,
    )

    # When a log line cannot be written, Python prints the original exception to stderr,
    # past the redaction above. Only development may do that.
    logging.raiseExceptions = not json

    formatter = structlog.stdlib.ProcessorFormatter(
        foreign_pre_chain=shared,
        processors=[
            structlog.stdlib.ProcessorFormatter.remove_processors_meta,
            renderer,
        ],
    )
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(formatter)

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(level)

    # Uvicorn installs its own handlers; send its records to the root handler instead.
    # Its access log is replaced by our request log line, which carries the request ID.
    for name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uv_logger = logging.getLogger(name)
        uv_logger.handlers.clear()
        uv_logger.propagate = True
    logging.getLogger("uvicorn.access").disabled = True


def bind_context(**values: Any) -> None:
    structlog.contextvars.bind_contextvars(**values)


def clear_context() -> None:
    structlog.contextvars.clear_contextvars()


def current_context() -> MutableMapping[str, Any]:
    return structlog.contextvars.get_contextvars()
