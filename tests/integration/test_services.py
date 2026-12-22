import asyncio
import contextlib

import httpx
from alembic import command
from alembic.config import Config
from saq import Queue, Status, Worker
from sqlalchemy import text
from sqlalchemy.ext.asyncio import create_async_engine

from app.core.config import Settings
from app.worker import JOBS, enqueue


async def test_ready_when_database_and_redis_are_up(client: httpx.AsyncClient) -> None:
    response = await client.get("/health/ready")
    assert response.status_code == 200, response.text
    assert response.json() == {"status": "ok", "checks": {"database": "ok", "redis": "ok"}}


def _alembic(url: str) -> Config:
    config = Config("alembic.ini")
    config.set_main_option("sqlalchemy.url", url)
    config.attributes["configure_logger"] = False
    return config


async def _current_revision(url: str) -> str | None:
    engine = create_async_engine(url)
    try:
        async with engine.connect() as conn:
            exists = await conn.scalar(text("SELECT to_regclass('alembic_version') IS NOT NULL"))
            if not exists:
                return None
            revision = await conn.scalar(text("SELECT version_num FROM alembic_version"))
            return None if revision is None else str(revision)
    finally:
        await engine.dispose()


async def test_migrations_upgrade_downgrade_upgrade(integration_settings: Settings) -> None:
    url = str(integration_settings.database_url)
    config = _alembic(url)
    # Alembic's env.py runs its own event loop, so call it from a worker thread.
    await asyncio.to_thread(command.upgrade, config, "head")
    assert await _current_revision(url) == "0001"
    await asyncio.to_thread(command.downgrade, config, "base")
    assert await _current_revision(url) is None
    await asyncio.to_thread(command.upgrade, config, "head")
    assert await _current_revision(url) == "0001"


async def _wait_for_result(queue: Queue, key: str) -> object:
    """Poll until the job completes. Callers bound it with `asyncio.timeout`."""
    while True:
        job = await queue.job(key)
        if job and job.status == Status.COMPLETE:
            return job.result
        await asyncio.sleep(0.05)


async def test_worker_runs_a_job_through_redis(integration_settings: Settings) -> None:
    queue = Queue.from_url(str(integration_settings.redis_url), name="chautari-test")
    await queue.connect()
    worker = Worker(queue=queue, functions=JOBS, concurrency=1)
    task = asyncio.create_task(worker.start())
    try:
        # Enqueued the instant the worker starts, when its first sweep runs: the
        # race that `enqueue()` survives through retries.
        job = await enqueue(queue, "ping")
        assert job is not None
        async with asyncio.timeout(15):
            assert await _wait_for_result(queue, job.key) == "pong"
    finally:
        await worker.stop()
        task.cancel()
        with contextlib.suppress(asyncio.CancelledError):
            await task
        await queue.disconnect()
