"""The transactional outbox (DS-06): side effects only after commit.

A service adds an outbox message in the same transaction as its business change.
If the transaction rolls back, the message never existed. After commit the
service "kicks" the relay; a cron job also runs it every minute, so a lost kick
(Redis down) only delays the work.

The relay job carries no arguments, and messages are read from PostgreSQL, so no
personal data passes through Redis. Each message is locked with
`FOR UPDATE SKIP LOCKED`, handled and marked processed in one transaction: two
relays never handle the same message. A handler may run again if the worker dies
after its side effect but before the commit, so handlers must be safe to repeat.
"""

import asyncio
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime, timedelta
from typing import Any, cast
from uuid import UUID

import structlog
from redis.exceptions import RedisError
from saq import Queue
from saq.types import Context
from sqlalchemy import (
    CheckConstraint,
    ColumnElement,
    DateTime,
    Index,
    Integer,
    String,
    and_,
    delete,
    func,
    or_,
    select,
    text,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import Mapped, mapped_column

from app.core.clock import Clock
from app.core.config import Settings
from app.core.db import Base, Database
from app.core.ids import new_id
from app.core.mail import Mailer
from app.core.storage import Storage

# Failed messages wait 1, 2, 4 ... minutes: the ten attempts span about 8.5 hours, so
# an email server outage does not lose them.
MAX_ATTEMPTS = 10
FIRST_RETRY_DELAY = timedelta(minutes=1)

RELAY_JOB = "relay_outbox"
# A relay run takes no new message after its budget, and no message may take longer than
# its timeout, so the job queue never kills a run in the middle of sending an email.
RELAY_BUDGET_S = 30.0
MESSAGE_TIMEOUT_S = 20.0
RELAY_JOB_TIMEOUT_S = 60

logger = structlog.get_logger(__name__)


class OutboxMessage(Base):
    __tablename__ = "outbox_messages"
    __table_args__ = (
        CheckConstraint("attempts >= 0", name="attempts_not_negative"),
        Index(
            "ix_outbox_messages_pending",
            "created_at",
            postgresql_where=text("processed_at IS NULL"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=new_id)
    kind: Mapped[str] = mapped_column(String(100))
    payload: Mapped[dict[str, str]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
    processed_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    last_error: Mapped[str | None] = mapped_column(String(200))
    next_attempt_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


@dataclass
class OutboxDeps:
    mailer: Mailer
    settings: Settings
    clock: Clock
    storage: Storage


@dataclass
class OutboxContext:
    session: AsyncSession
    mailer: Mailer
    settings: Settings
    clock: Clock
    storage: Storage


OutboxHandler = Callable[[OutboxContext, dict[str, str]], Awaitable[None]]
HANDLERS: dict[str, OutboxHandler] = {}
CAN_WAIT: set[str] = set()


def register_handler(kind: str, handler: OutboxHandler, *, can_wait: bool = False) -> None:
    """`can_wait`: handled after all others, so its delays never hold up an email."""
    HANDLERS[kind] = handler
    if can_wait:
        CAN_WAIT.add(kind)


# Repository: the only place that queries the outbox table.


async def add_outbox_message(session: AsyncSession, kind: str, payload: dict[str, str]) -> UUID:
    """Add a message to the caller's transaction. The caller commits."""
    message = OutboxMessage(id=new_id(), kind=kind, payload=payload)
    session.add(message)
    await session.flush()
    return message.id


async def delete_outbox_messages(session: AsyncSession, payload: dict[str, str]) -> None:
    """Delete messages whose payload holds these values, waiting for any being handled.
    Call it before locking rows a handler uses: the handler locks its message first."""
    await session.execute(delete(OutboxMessage).where(OutboxMessage.payload.contains(payload)))


def _due(now: datetime) -> ColumnElement[bool]:
    return and_(
        OutboxMessage.processed_at.is_(None),
        OutboxMessage.attempts < MAX_ATTEMPTS,
        or_(OutboxMessage.next_attempt_at.is_(None), OutboxMessage.next_attempt_at <= now),
    )


async def _pending_ids(session: AsyncSession, now: datetime, limit: int) -> list[UUID]:
    rows = await session.scalars(
        select(OutboxMessage.id)
        .where(_due(now))
        .order_by(OutboxMessage.kind.in_(CAN_WAIT), OutboxMessage.created_at, OutboxMessage.id)
        .limit(limit)
    )
    return list(rows)


async def _lock_pending(
    session: AsyncSession, message_id: UUID, now: datetime
) -> OutboxMessage | None:
    return await session.scalar(
        select(OutboxMessage)
        .where(OutboxMessage.id == message_id, _due(now))
        .with_for_update(skip_locked=True)
    )


async def _record_failure(
    session: AsyncSession, message_id: UUID, error: str, next_attempt_at: datetime
) -> None:
    await session.execute(
        update(OutboxMessage)
        .where(OutboxMessage.id == message_id)
        .values(
            attempts=OutboxMessage.attempts + 1,
            last_error=error[:200],
            next_attempt_at=next_attempt_at,
        )
    )


# Processing


async def process_message(db: Database, deps: OutboxDeps, message_id: UUID) -> bool:
    """Handle one message. False if it is done already or another worker has it."""
    async with db.sessionmaker() as session:
        message = await _lock_pending(session, message_id, deps.clock.now())
        if message is None:
            return False
        kind, attempt = message.kind, message.attempts + 1
        try:
            handler = HANDLERS[message.kind]
            context = OutboxContext(session, deps.mailer, deps.settings, deps.clock, deps.storage)
            async with asyncio.timeout(MESSAGE_TIMEOUT_S):
                await handler(context, dict(message.payload))
            message.processed_at = deps.clock.now()
            message.payload = {}  # it may hold an email address, no longer needed
            await session.commit()
        except Exception as exc:
            await session.rollback()
            async with db.sessionmaker() as failure_session:
                retry_at = deps.clock.now() + FIRST_RETRY_DELAY * 2 ** (attempt - 1)
                await _record_failure(failure_session, message_id, type(exc).__name__, retry_at)
                await failure_session.commit()
            if attempt >= MAX_ATTEMPTS:  # alert on this event: nobody will get this message
                logger.exception("outbox_message_given_up", message_id=str(message_id), kind=kind)
            raise
    return True


async def drain_outbox(db: Database, deps: OutboxDeps, limit: int = 100) -> int:
    """Handle due messages in order, until the time is up. Returns how many were handled;
    the next run takes the rest."""
    stop_at = time.monotonic() + RELAY_BUDGET_S
    async with db.sessionmaker() as session:
        ids = await _pending_ids(session, deps.clock.now(), limit)
    handled = 0
    for message_id in ids:
        if time.monotonic() >= stop_at:
            break
        try:
            handled += await process_message(db, deps, message_id)
        except Exception:
            logger.exception("outbox_message_failed", message_id=str(message_id))
    return handled


async def relay_outbox(ctx: Context, /) -> int:
    """SAQ job: drain the outbox. The worker's startup puts `db` and `outbox_deps` in ctx."""
    extra = cast("dict[str, Any]", ctx)
    return await drain_outbox(extra["db"], extra["outbox_deps"])


async def close_queue(queue: Queue) -> None:
    """Disconnect without failing when Redis is already gone (shutdown must finish)."""
    try:
        await queue.disconnect()
    except (RedisError, OSError) as exc:
        logger.warning("queue_close_failed", error=type(exc).__name__)


async def kick_relay(queue: Queue) -> None:
    """Ask a worker to drain the outbox now. Best effort: the cron job catches up."""
    try:
        await queue.enqueue(RELAY_JOB, retries=3, timeout=RELAY_JOB_TIMEOUT_S)
    except (RedisError, OSError) as exc:
        logger.warning("outbox_kick_failed", error=type(exc).__name__)
