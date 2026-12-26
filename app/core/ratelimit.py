"""Rate limits in Redis (RL-01..RL-04, RL-07).

Two kinds:

- `hit`: a fixed-window counter ("20 per IP per 15 minutes").
- `reserve_attempt`: progressive delays for password checks ("after the 3rd wrong
  one, wait 2 s, then 4 s; after the 5th, wait out the window"). The attempt is
  counted before the slow check, so parallel guesses get no extra tries, and
  `reset` forgets the count once a password was right. Keyed on account and IP
  together, so an attacker elsewhere cannot lock the owner out.

Each check is one Lua script, so parallel requests cannot slip past a limit.
Keys hold a hash of the subject, never an email or IP. If Redis is down, visitor
limits let the request through (and log it); admin limits refuse it.
"""

import hashlib
import math
from dataclasses import dataclass
from http import HTTPStatus

import structlog
from fastapi import Request
from redis.asyncio import Redis
from redis.exceptions import RedisError

from app.core.errors import AppError, ErrorCode, RateLimitedError

logger = structlog.get_logger(__name__)

_HIT = """
local n = redis.call('INCR', KEYS[1])
if n == 1 then redis.call('EXPIRE', KEYS[1], ARGV[1]) end
return {n, redis.call('TTL', KEYS[1])}
"""

_ATTEMPT = """
local wait = redis.call('PTTL', KEYS[2])
if wait > 0 then return wait end
local f = redis.call('INCR', KEYS[1])
if f == 1 then redis.call('EXPIRE', KEYS[1], ARGV[1]) end
local free, max_failures, cap = tonumber(ARGV[2]), tonumber(ARGV[3]), tonumber(ARGV[4])
local block = 0
if f >= max_failures then
  block = redis.call('TTL', KEYS[1])
elseif f > free then
  block = math.min(math.floor(2 ^ (f - free)), cap)
end
if block > 0 then redis.call('SET', KEYS[2], '1', 'EX', block) end
return 0
"""


@dataclass(frozen=True)
class Limit:
    name: str
    limit: int
    window_s: int


def _digest(subject: str) -> str:
    return hashlib.sha256(subject.encode()).hexdigest()[:32]


class RateLimiter:
    def __init__(self, redis: Redis, *, fail_open: bool) -> None:
        self._redis = redis
        self._fail_open = fail_open

    def _unavailable(self, exc: Exception) -> None:
        logger.warning("rate_limit_unavailable", error=type(exc).__name__)
        if not self._fail_open:
            raise AppError(
                "Sign-in is unavailable right now.",
                status_code=HTTPStatus.SERVICE_UNAVAILABLE,
                code=ErrorCode.SERVER,
            ) from exc

    async def _add(self, limit: Limit, subject: str) -> tuple[int, int]:
        """Count one event: how many in this window, and the seconds left in it."""
        key = f"rl:{limit.name}:{_digest(subject)}"
        try:
            count, ttl = await self._redis.eval(_HIT, 1, key, limit.window_s)
        except (RedisError, OSError) as exc:
            self._unavailable(exc)
            return 0, 0
        return int(count), int(ttl)

    async def hit(self, limit: Limit, subject: str) -> None:
        count, ttl = await self._add(limit, subject)
        if count > limit.limit:
            raise RateLimitedError(retry_after=max(1, ttl))

    async def count(self, limit: Limit, subject: str) -> int:
        """Count one event without refusing any."""
        count, _ = await self._add(limit, subject)
        return count

    def _failure_keys(self, scope: str, subject: str) -> tuple[str, str]:
        digest = _digest(subject)
        return f"rl:{scope}:f:{digest}", f"rl:{scope}:b:{digest}"

    async def reserve_attempt(  # noqa: PLR0913  # the progressive-delay policy, all keyword
        self,
        scope: str,
        subject: str,
        *,
        free: int = 2,
        max_failures: int = 5,
        window_s: int = 900,
        cap_s: int = 300,
    ) -> None:
        """Count one attempt, or refuse it while a wait is running. Call `reset` after a
        success; an attempt that is not reset stays counted as a failure."""
        failures_key, block_key = self._failure_keys(scope, subject)
        try:
            wait_ms = int(
                await self._redis.eval(
                    _ATTEMPT, 2, failures_key, block_key, window_s, free, max_failures, cap_s
                )
            )
        except (RedisError, OSError) as exc:
            self._unavailable(exc)
            return
        if wait_ms > 0:
            raise RateLimitedError(retry_after=max(1, math.ceil(wait_ms / 1000)))

    async def reset(self, scope: str, subject: str) -> None:
        try:
            await self._redis.delete(*self._failure_keys(scope, subject))
        except (RedisError, OSError) as exc:
            self._unavailable(exc)


def visitor_limiter(request: Request) -> RateLimiter:
    """Visitor limits fail open: losing Redis must not stop people signing in."""
    return RateLimiter(request.app.state.redis, fail_open=True)


def admin_limiter(request: Request) -> RateLimiter:
    """Admin limits fail closed: without them, guessing would be unlimited (SA-11)."""
    return RateLimiter(request.app.state.redis, fail_open=False)
