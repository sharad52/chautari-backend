"""The outbox against real PostgreSQL and Redis (DS-06, VA-05)."""

import asyncio
import itertools
from collections.abc import Iterator
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from uuid import UUID

import pytest
from saq import Queue
from sqlalchemy import select

from app.core import outbox
from app.core.config import Settings
from app.core.db import Database
from app.core.logging import configure_logging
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
from app.modules.bookings.refresh import REFRESH_PAGES
from app.worker import CRON_JOBS, QUEUE_NAME
from tests.helpers import UNREACHABLE_REDIS_URL, FakeClock, RecordingMailer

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


async def test_message_given_up_after_max_attempts(
    db: Database, outbox_deps: OutboxDeps, capsys: pytest.CaptureFixture[str]
) -> None:
    configure_logging()  # writes into the capture
    clock = FakeClock()
    outbox_deps.clock = clock
    message_id = await _add(db, "test.fail", {})
    for _ in range(MAX_ATTEMPTS + 2):
        await drain_outbox(db, outbox_deps)
        clock.advance(days=1)
    assert (await _message(db, message_id)).attempts == MAX_ATTEMPTS
    assert capsys.readouterr().out.count("outbox_message_given_up") == 1


async def test_failed_message_waits_longer_after_each_attempt(
    db: Database, outbox_deps: OutboxDeps
) -> None:
    """A short outage must not use up the attempts, however often the relay runs."""
    clock = FakeClock()
    outbox_deps.clock = clock
    message_id = await _add(db, "test.fail", {})
    for _ in range(20):
        await drain_outbox(db, outbox_deps)
    assert (await _message(db, message_id)).attempts == 1
    clock.advance(seconds=60)
    await drain_outbox(db, outbox_deps)
    clock.advance(seconds=60)
    await drain_outbox(db, outbox_deps)
    message = await _message(db, message_id)
    assert message.attempts == 2
    assert message.next_attempt_at == clock.now() + timedelta(seconds=60)


async def test_message_is_delivered_after_a_two_hour_outage(
    db: Database, outbox_deps: OutboxDeps
) -> None:
    clock = FakeClock()
    outbox_deps.clock = clock
    message_id = await _add(db, "test.fail", {})
    for _ in range(120):
        await drain_outbox(db, outbox_deps)
        clock.advance(minutes=1)

    async def works(_ctx: OutboxContext, payload: dict[str, str]) -> None:
        calls.append(payload)

    register_handler("test.fail", works)
    clock.advance(hours=3)
    assert await drain_outbox(db, outbox_deps) == 1
    assert (await _message(db, message_id)).processed_at is not None


async def test_hanging_message_counts_as_an_attempt_and_lets_others_through(
    db: Database, outbox_deps: OutboxDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    async def hang(_ctx: OutboxContext, _payload: dict[str, str]) -> None:
        await asyncio.sleep(30)

    register_handler("test.hang", hang)
    monkeypatch.setattr(outbox, "MESSAGE_TIMEOUT_S", 0.2)
    stuck = await _add(db, "test.hang", {})
    await _add(db, "test.record", {"n": "1"})
    assert await drain_outbox(db, outbox_deps) == 1
    assert calls == [{"n": "1"}]
    message = await _message(db, stuck)
    assert (message.attempts, message.last_error) == (1, "TimeoutError")


async def test_relay_stops_taking_messages_when_its_time_is_up(
    db: Database, outbox_deps: OutboxDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    # Every look at the clock is one second later: a busy machine changes nothing.
    ticks = itertools.count()
    monkeypatch.setattr(outbox, "time", SimpleNamespace(monotonic=lambda: next(ticks)))
    monkeypatch.setattr(outbox, "RELAY_BUDGET_S", 2.5)
    for n in range(5):
        await _add(db, "test.record", {"n": str(n)})
    assert await drain_outbox(db, outbox_deps) == 2
    assert await drain_outbox(db, outbox_deps) == 2
    assert await drain_outbox(db, outbox_deps) == 1


def test_relay_job_outlives_its_slowest_run() -> None:
    longest = outbox.RELAY_BUDGET_S + outbox.MESSAGE_TIMEOUT_S
    assert longest < outbox.RELAY_JOB_TIMEOUT_S
    timeouts = [job.timeout for job in CRON_JOBS if job.function is outbox.relay_outbox]
    assert timeouts == [outbox.RELAY_JOB_TIMEOUT_S]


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
    start = datetime(2026, 1, 1, tzinfo=UTC)
    for n in (1, 2, 0):  # with times of our own: the clock of a computer can jump back
        message_id = await _add(db, "test.record", {"n": str(n)})
        async with db.sessionmaker() as session:
            message = await session.get_one(OutboxMessage, message_id)
            message.created_at = start + timedelta(seconds=n)
            await session.commit()
    assert await drain_outbox(db, outbox_deps) == 3
    assert [c["n"] for c in calls] == ["0", "1", "2"]


@pytest.mark.usefixtures("redis_client")  # an empty Redis
async def test_page_refreshes_wait_for_everything_else(
    db: Database, outbox_deps: OutboxDeps, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A frontend that hangs must not hold up a password reset."""
    seen: list[str] = []

    def note(kind: str) -> outbox.OutboxHandler:
        async def handler(ctx: OutboxContext, payload: dict[str, str]) -> None:
            seen.append(kind)

        return handler

    monkeypatch.setitem(outbox.HANDLERS, REFRESH_PAGES, note("refresh"))
    monkeypatch.setitem(outbox.HANDLERS, "test.email", note("email"))
    for kind in (REFRESH_PAGES, REFRESH_PAGES, "test.email"):
        await _add(db, kind, {})
    assert await drain_outbox(db, outbox_deps) == 3
    assert seen == ["email", "refresh", "refresh"]


async def test_kick_relay_enqueues_a_relay_job(migrated: Settings) -> None:
    queue = Queue.from_url(str(migrated.redis_url), name=QUEUE_NAME)
    try:
        before = await queue.count("queued")
        await kick_relay(queue)
        assert await queue.count("queued") == before + 1
        assert [job.timeout async for job in queue.iter_jobs()] == [outbox.RELAY_JOB_TIMEOUT_S]
    finally:
        await queue.disconnect()


async def test_kick_relay_swallows_redis_errors() -> None:
    queue = Queue.from_url(UNREACHABLE_REDIS_URL, name=QUEUE_NAME)
    await kick_relay(queue)
    await close_queue(queue)
