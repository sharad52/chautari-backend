"""Background job entry point (SAQ on Redis).

Run with `chautari worker`. Jobs carry IDs, never personal data, and must be
idempotent: SAQ retries a job whose worker died. Domain modules add their job
functions to `JOBS`.
"""

from typing import Any

import structlog
from saq import Job, Queue
from saq.types import Context, SettingsDict

from app.core.config import get_settings
from app.core.logging import configure_logging

QUEUE_NAME = "chautari"

# SAQ's periodic sweep can abort a job dequeued in the same instant (it is in the
# active list but not yet marked active). With retries, a swept job is queued
# again instead of lost. Jobs are idempotent, so a retry is always safe.
DEFAULT_JOB_RETRIES = 3

logger = structlog.get_logger(__name__)


async def enqueue(queue: Queue, job: str, **kwargs: Any) -> Job | None:
    """Enqueue a job with safe defaults. Pass IDs, never personal data."""
    kwargs.setdefault("retries", DEFAULT_JOB_RETRIES)
    return await queue.enqueue(job, **kwargs)


async def ping(_ctx: Context) -> str:
    """A no-op job, used to check that a worker is consuming the queue."""
    return "pong"


JOBS: list[Any] = [ping]


async def _startup(_ctx: Context) -> None:
    logger.info("worker_startup", queue=QUEUE_NAME)


async def _shutdown(_ctx: Context) -> None:
    logger.info("worker_shutdown", queue=QUEUE_NAME)


def create_queue() -> Queue:
    return Queue.from_url(str(get_settings().redis_url), name=QUEUE_NAME)


def get_worker_settings() -> SettingsDict[Context]:
    """Worker settings. SAQ imports this by its dotted path and calls it."""
    settings = get_settings()
    configure_logging(level=settings.log_level, json=not settings.is_development)
    return {
        "queue": create_queue(),
        "functions": JOBS,
        "concurrency": 10,
        "startup": _startup,
        "shutdown": _shutdown,
    }
