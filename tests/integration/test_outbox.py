"""The outbox against real PostgreSQL and Redis (DS-06, VA-05)."""

import asyncio
from collections.abc import Iterator
from uuid import UUID

import pytest
from saq import Queue
from sqlalchemy import select

from app.core.config import Settings
from app.core.db import Database
from app.core.mail import EmailMessage
from app.core.outbox import (
    HANDLERS,
    MAX_ATTEMPTS,
    OutboxContext,
    OutboxDeps,
    OutboxMessage,
    add_outbox_message,
    close_queue,
    drain_outbox,
    kick_relay,
    process_message,
    register_handler,
)
from app.worker import QUEUE_NAME
from tests.helpers import UNREACHABLE_REDIS_URL, RecordingMailer

calls: list[dict[str, str]] = []


@pytest.fixture(autouse=True)
def handlers() -> Iterator[None]:
    calls.clear()
    saved = dict(HANDLERS)

    async def record(_ctx: OutboxContext, payload: dict[str, str]) -> None:
        calls.append(payload)

    async def fail(_ctx: OutboxContext, _payload: dict[str, str]) -> None:
        raise RuntimeError("smtp down")

    async def slow(_ctx: OutboxContext, payload: dict[str, str]) -> None:
        await asyncio.sleep(0.2)
        calls.append(payload)

    async def send(ctx: OutboxContext, payload: dict[str, str]) -> None:
        await ctx.mailer.send(EmailMessage(to=payload["to"], subject="Hi", text="Hello"))

    register_handler("test.record", record)
    register_handler("test.fail", fail)
    register_handler("test.slow", slow)
    register_handler("test.send", send)
    yield
    HANDLERS.clear()
    HANDLERS.update(saved)


async def _add(db: Database, kind: str, payload: dict[str, str]) -> UUID:
    async with db.sessionmaker() as session:
        message_id = await add_outbox_message(session, kind, payload)
        await session.commit()
    return message_id


async def _message(db: Database, message_id: UUID) -> OutboxMessage:
    async with db.sessionmaker() as session:
        message = await session.scalar(select(OutboxMessage).where(OutboxMessage.id == message_id))
        assert message is not None
        return message


async def test_message_processed_once(db: Database, outbox_deps: OutboxDeps) -> None:
    message_id = await _add(db, "test.record", {"visitor_id": "v1"})
    assert await drain_outbox(db, outbox_deps) == 1
    assert calls == [{"visitor_id": "v1"}]
    assert await drain_outbox(db, outbox_deps) == 0
    assert calls == [{"visitor_id": "v1"}]
    assert (await _message(db, message_id)).processed_at is not None


async def test_handler_can_send_mail(
    db: Database, outbox_deps: OutboxDeps, mailer: RecordingMailer
) -> None:
    await _add(db, "test.send", {"to": "asha@example.com"})
    await drain_outbox(db, outbox_deps)
    assert [m.to for m in mailer.sent] == ["asha@example.com"]


async def test_handler_failure_keeps_message_pending_and_counts_attempt(
    db: Database, outbox_deps: OutboxDeps
) -> None:
    message_id = await _add(db, "test.fail", {})
    assert await drain_outbox(db, outbox_deps) == 0
    message = await _message(db, message_id)
    assert message.processed_at is None
    assert message.attempts == 1
    assert message.last_error == "RuntimeError"


async def test_payload_is_cleared_once_handled_and_kept_after_a_failure(
    db: Database, outbox_deps: OutboxDeps
) -> None:
    """Payloads may hold an email address: keep it only while it is still needed."""
    handled = await _add(db, "test.record", {"email": "asha@example.com"})
    failed = await _add(db, "test.fail", {"email": "bina@example.com"})
    await drain_outbox(db, outbox_deps)
    assert calls == [{"email": "asha@example.com"}]
    assert (await _message(db, handled)).payload == {}
    assert (await _message(db, failed)).payload == {"email": "bina@example.com"}


async def test_message_given_up_after_max_attempts(db: Database, outbox_deps: OutboxDeps) -> None:
    message_id = await _add(db, "test.fail", {})
    for _ in range(MAX_ATTEMPTS + 2):
        await drain_outbox(db, outbox_deps)
    assert (await _message(db, message_id)).attempts == MAX_ATTEMPTS


async def test_unknown_kind_is_a_failure_not_a_crash(db: Database, outbox_deps: OutboxDeps) -> None:
    message_id = await _add(db, "test.nobody", {})
    assert await drain_outbox(db, outbox_deps) == 0
    assert (await _message(db, message_id)).last_error == "KeyError"


async def test_concurrent_processing_runs_handler_once(
    db: Database, outbox_deps: OutboxDeps
) -> None:
    message_id = await _add(db, "test.slow", {"n": "1"})
    results = await asyncio.gather(
        process_message(db, outbox_deps, message_id), process_message(db, outbox_deps, message_id)
    )
    assert sorted(results) == [False, True]
    assert calls == [{"n": "1"}]


async def test_message_added_in_rolled_back_transaction_never_runs(
    db: Database, outbox_deps: OutboxDeps
) -> None:
    async with db.sessionmaker() as session:
        await add_outbox_message(session, "test.record", {"n": "1"})
        await session.rollback()
    assert await drain_outbox(db, outbox_deps) == 0
    assert calls == []


async def test_messages_processed_in_order(db: Database, outbox_deps: OutboxDeps) -> None:
    for n in range(3):
        await _add(db, "test.record", {"n": str(n)})
    assert await drain_outbox(db, outbox_deps) == 3
    assert [c["n"] for c in calls] == ["0", "1", "2"]


async def test_kick_relay_enqueues_a_relay_job(migrated: Settings) -> None:
    queue = Queue.from_url(str(migrated.redis_url), name=QUEUE_NAME)
    try:
        before = await queue.count("queued")
        await kick_relay(queue)
        assert await queue.count("queued") == before + 1
    finally:
        await queue.disconnect()


async def test_kick_relay_swallows_redis_errors() -> None:
    queue = Queue.from_url(UNREACHABLE_REDIS_URL, name=QUEUE_NAME)
    await kick_relay(queue)
    await close_queue(queue)
