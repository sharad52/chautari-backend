"""Password hashing and the breached-password check (VA-01, decision D3).

Argon2id runs in a worker thread so a login never blocks the event loop. A
missing account is verified against a dummy hash, so it costs the same time as a
wrong password.

The breach check uses the Have I Been Pwned range API: only the first five
characters of the password's SHA-1 leave the server. If the service is slow or
down, the check passes (a warning is logged) rather than blocking signups.
"""

import asyncio
import hashlib
import secrets
from typing import Protocol

import httpx
import structlog
from argon2 import PasswordHasher as Argon2Hasher
from argon2 import Type
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError

HIBP_RANGE_URL = "https://api.pwnedpasswords.com/range/"
HIBP_TIMEOUT_SECONDS = 2.0
HIBP_PREFIX_LENGTH = 5

logger = structlog.get_logger(__name__)


class PasswordHasher:
    def __init__(self, *, time_cost: int, memory_kib: int, parallelism: int = 4) -> None:
        self._argon2 = Argon2Hasher(
            time_cost=time_cost,
            memory_cost=memory_kib,
            parallelism=parallelism,
            type=Type.ID,
        )
        self._dummy = self._argon2.hash(secrets.token_urlsafe(24))

    async def hash(self, password: str) -> str:
        return await asyncio.to_thread(self._argon2.hash, password)

    def _verify(self, stored: str, password: str) -> bool:
        try:
            return self._argon2.verify(stored, password)
        except (VerifyMismatchError, VerificationError, InvalidHashError):
            return False

    async def verify(self, stored: str | None, password: str) -> bool:
        """True if `password` matches. With no stored hash, does the same work and fails."""
        if stored is None:
            await asyncio.to_thread(self._verify, self._dummy, password)
            return False
        return await asyncio.to_thread(self._verify, stored, password)

    def needs_rehash(self, stored: str) -> bool:
        return self._argon2.check_needs_rehash(stored)


class BreachChecker(Protocol):
    async def is_breached(self, password: str) -> bool: ...


class DisabledBreachChecker:
    async def is_breached(self, password: str) -> bool:
        return False


class HibpBreachChecker:
    def __init__(self, client: httpx.AsyncClient) -> None:
        self._client = client

    async def is_breached(self, password: str) -> bool:
        digest = hashlib.sha1(password.encode(), usedforsecurity=False).hexdigest().upper()
        prefix, suffix = digest[:HIBP_PREFIX_LENGTH], digest[HIBP_PREFIX_LENGTH:]
        try:
            response = await self._client.get(
                HIBP_RANGE_URL + prefix,
                headers={"Add-Padding": "true"},
                timeout=HIBP_TIMEOUT_SECONDS,
            )
            response.raise_for_status()
        except httpx.HTTPError as exc:
            logger.warning("breach_check_unavailable", error=type(exc).__name__)
            return False
        for line in response.text.splitlines():
            candidate, _, count = line.strip().partition(":")
            if candidate == suffix:
                return count.strip().isdigit() and int(count) > 0
        return False
