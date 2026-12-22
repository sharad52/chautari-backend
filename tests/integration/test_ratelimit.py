"""The Redis rate limiter against real Redis (RL-01..RL-04, RL-07)."""

import asyncio

import pytest
from redis.asyncio import Redis

from app.core.errors import AppError, ErrorCode, RateLimitedError
from app.core.ratelimit import Limit, RateLimiter
from tests.helpers import UNREACHABLE_REDIS_URL

SUBJECT = "asha@example.com|203.0.113.9"


async def test_hit_allows_up_to_limit_then_429_with_retry_after(redis_client: Redis) -> None:
    limiter = RateLimiter(redis_client, fail_open=True)
    limit = Limit("t", 3, 60)
    for _ in range(3):
        await limiter.hit(limit, SUBJECT)
    with pytest.raises(RateLimitedError) as caught:
        await limiter.hit(limit, SUBJECT)
    assert caught.value.retry_after is not None
    assert 1 <= caught.value.retry_after <= 60


async def test_subjects_are_counted_separately(redis_client: Redis) -> None:
    limiter = RateLimiter(redis_client, fail_open=True)
    limit = Limit("t", 1, 60)
    await limiter.hit(limit, "one")
    await limiter.hit(limit, "two")


async def test_parallel_hits_never_exceed_limit(redis_client: Redis) -> None:
    limiter = RateLimiter(redis_client, fail_open=True)
    limit = Limit("p", 10, 60)
    results = await asyncio.gather(
        *(limiter.hit(limit, SUBJECT) for _ in range(50)), return_exceptions=True
    )
    assert sum(result is None for result in results) == 10
    assert all(isinstance(r, RateLimitedError) for r in results if r is not None)


async def _retry_after(limiter: RateLimiter) -> int | None:
    try:
        await limiter.check_blocked("login", SUBJECT)
    except RateLimitedError as exc:
        return exc.retry_after
    return None


async def test_progressive_block_grows_then_locks_for_window(redis_client: Redis) -> None:
    limiter = RateLimiter(redis_client, fail_open=True)
    observed = []
    for _ in range(5):
        await limiter.record_failure("login", SUBJECT)
        observed.append(await _retry_after(limiter))
    assert observed[:4] == [None, None, 2, 4]
    assert observed[4] is not None
    assert observed[4] >= 890


async def test_progressive_block_is_capped(redis_client: Redis) -> None:
    limiter = RateLimiter(redis_client, fail_open=True)
    for _ in range(8):
        await limiter.record_failure("x", SUBJECT, max_failures=100, cap_s=10)
    with pytest.raises(RateLimitedError) as caught:
        await limiter.check_blocked("x", SUBJECT)
    assert caught.value.retry_after == 10


async def test_reset_clears_failures_and_block(redis_client: Redis) -> None:
    limiter = RateLimiter(redis_client, fail_open=True)
    for _ in range(4):
        await limiter.record_failure("login", SUBJECT)
    await limiter.reset("login", SUBJECT)
    assert await _retry_after(limiter) is None
    await limiter.record_failure("login", SUBJECT)
    assert await _retry_after(limiter) is None


async def test_keys_hold_no_subject_text(redis_client: Redis) -> None:
    limiter = RateLimiter(redis_client, fail_open=True)
    await limiter.hit(Limit("t", 5, 60), SUBJECT)
    await limiter.record_failure("login", SUBJECT)
    keys = [key async for key in redis_client.scan_iter("*")]
    assert keys
    assert all("asha" not in key and "203.0.113" not in key for key in keys)


async def test_fail_open_when_redis_is_down() -> None:
    redis = Redis.from_url(UNREACHABLE_REDIS_URL, socket_connect_timeout=1)
    limiter = RateLimiter(redis, fail_open=True)
    try:
        await limiter.hit(Limit("t", 1, 60), SUBJECT)
        await limiter.hit(Limit("t", 1, 60), SUBJECT)
        await limiter.check_blocked("login", SUBJECT)
        await limiter.record_failure("login", SUBJECT)
        await limiter.reset("login", SUBJECT)
    finally:
        await redis.aclose()


async def test_fail_closed_when_redis_is_down() -> None:
    redis = Redis.from_url(UNREACHABLE_REDIS_URL, socket_connect_timeout=1)
    limiter = RateLimiter(redis, fail_open=False)
    try:
        with pytest.raises(AppError) as caught:
            await limiter.hit(Limit("t", 1, 60), SUBJECT)
        assert caught.value.status == 503
        assert caught.value.error_code is ErrorCode.SERVER
    finally:
        await redis.aclose()
