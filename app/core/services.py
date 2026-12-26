"""Long-lived helpers the request handlers share, built once per app.

Tests pass their own `Services` to `create_app` (a fake clock, a breach checker
that needs no network) instead of patching modules.
"""

from dataclasses import dataclass

import httpx

from app.core.clock import Clock, SystemClock
from app.core.config import Settings
from app.core.passwords import (
    BreachChecker,
    DisabledBreachChecker,
    HibpBreachChecker,
    PasswordHasher,
)
from app.core.storage import Storage


@dataclass
class Services:
    clock: Clock
    hasher: PasswordHasher
    breach_checker: BreachChecker
    storage: Storage


def build_services(settings: Settings, http_client: httpx.AsyncClient | None = None) -> Services:
    checker: BreachChecker
    if settings.breach_check_enabled:
        checker = HibpBreachChecker(http_client or httpx.AsyncClient())
    else:
        checker = DisabledBreachChecker()
    return Services(
        clock=SystemClock(),
        hasher=PasswordHasher(
            time_cost=settings.password_hash_time_cost,
            memory_kib=settings.password_hash_memory_kib,
        ),
        breach_checker=checker,
        storage=Storage(settings),
    )
