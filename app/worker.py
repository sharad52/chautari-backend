"""Background job entry point (SAQ on Redis).

Run with `chautari worker`. Jobs carry IDs, never personal data, and must be
idempotent: SAQ retries a job whose worker died. Domain modules add their job
functions to `JOBS`.
"""

from typing import Any

import structlog
from saq import CronJob, Job, Queue
from saq.types import Context, SettingsDict

from app.core.clock import SystemClock
from app.core.config import get_settings
from app.core.db import Database
from app.core.logging import configure_logging
from app.core.mail import SmtpMailer
from app.core.outbox import RELAY_JOB_TIMEOUT_S, OutboxDeps, relay_outbox
from app.core.storage import Storage
from app.modules.admins import emails as admin_emails  # noqa: F401  # registers handlers
from app.modules.audit.jobs import CLEAN_AUDIT_LOG_TIMEOUT_S, clean_audit_log
from app.modules.bookings.jobs import (
    ASK_TIMEOUT_S,
    CLEAN_TIMEOUT_S,
    EXPIRE_TIMEOUT_S,
    ask_about_payments,
    clean_booking_records,
    expire_bookings,
)
from app.modules.bookings.provider import build_provider
from app.modules.media import jobs as media_jobs  # noqa: F401  # registers handlers
from app.modules.visitors import emails  # noqa: F401  # registers handlers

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


JOBS: list[Any] = [
    ping,
    relay_outbox,
    clean_audit_log,
    ask_about_payments,
    expire_bookings,
    clean_booking_records,
]
# The relay also runs every minute, so a message whose kick was lost still goes out.
CRON_JOBS: list[CronJob[Context]] = [
    CronJob(relay_outbox, cron="* * * * *", timeout=RELAY_JOB_TIMEOUT_S),
    # 20:15 UTC is 02:00 in Nepal.
    CronJob(clean_audit_log, cron="15 20 * * *", timeout=CLEAN_AUDIT_LOG_TIMEOUT_S),
    CronJob(expire_bookings, cron="* * * * *", timeout=EXPIRE_TIMEOUT_S),
    CronJob(ask_about_payments, cron="* * * * *", timeout=ASK_TIMEOUT_S),
    CronJob(clean_booking_records, cron="30 20 * * *", timeout=CLEAN_TIMEOUT_S),
]


async def _startup(ctx: Context) -> None:
    settings = get_settings()
    context: dict[str, Any] = ctx  # type: ignore[assignment]
    context["db"] = Database.from_settings(settings)
    context["outbox_deps"] = OutboxDeps(
        mailer=SmtpMailer(settings),
        settings=settings,
        clock=SystemClock(),
        storage=Storage(settings),
    )
    context["payment_provider"] = build_provider(settings, context["outbox_deps"].clock)
    logger.info("worker_startup", queue=QUEUE_NAME)


async def _shutdown(ctx: Context) -> None:
    context: dict[str, Any] = ctx  # type: ignore[assignment]
    database = context.get("db")
    if database is not None:
        await database.dispose()
    outbox_deps = context.get("outbox_deps")
    if outbox_deps is not None:
        await outbox_deps.storage.close()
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
        "cron_jobs": CRON_JOBS,
        "concurrency": 10,
        "startup": _startup,
        "shutdown": _shutdown,
    }
