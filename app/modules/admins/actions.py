"""What signing in and "My security" share: audit entries, failure alerts and codes."""

import secrets
from collections.abc import Sequence
from datetime import datetime
from typing import Literal

from saq import Queue
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import totp
from app.core.bff import RequestMeta
from app.core.config import Settings
from app.core.ids import new_id
from app.core.outbox import add_outbox_message, kick_relay
from app.core.ratelimit import RateLimiter
from app.core.security import keyed_hash
from app.core.services import Services
from app.modules.admins import emails
from app.modules.admins.limits import (
    CODE_FAILURES,
    CODE_FREE_FAILURES,
    CODE_MAX_FAILURES,
    CODES_PER_ACCOUNT,
    FAILURE_ALERT,
)
from app.modules.admins.models import AdminUser
from app.modules.admins.repository import AdminRepository
from app.modules.admins.sessions import AdminSessionService
from app.modules.audit.service import SYSTEM, Actor, AuditService, Change

RECOVERY_CODES = 10
RECOVERY_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ23456789"


def new_recovery_code() -> str:
    letters = "".join(secrets.choice(RECOVERY_ALPHABET) for _ in range(10))
    return f"{letters[:5]}-{letters[5:]}"


def actor_of(admin: AdminUser) -> Actor:
    return Actor("admin", admin.id, admin.name)


class AdminActions:
    def __init__(  # the collaborators, all injected
        self,
        session: AsyncSession,
        services: Services,
        settings: Settings,
        limiter: RateLimiter,
        queue: Queue,
    ) -> None:
        self.session = session
        self.services = services
        self.settings = settings
        self.limiter = limiter
        self.queue = queue
        self.repo = AdminRepository(session)
        self.audit = AuditService(session, services.clock)
        self.sessions = AdminSessionService(self.repo, settings, services.clock)

    async def _commit_and_kick(self) -> None:
        await self.session.commit()
        await kick_relay(self.queue)

    async def _record(  # noqa: PLR0913  # one argument per part of an entry
        self,
        admin: AdminUser | None,
        action: str,
        outcome: Literal["success", "failure"],
        meta: RequestMeta,
        *,
        entity: tuple[str, str] | None = None,
        changes: Sequence[Change] = (),
    ) -> None:
        actor = actor_of(admin) if admin else SYSTEM
        await self.audit.record(actor, action, outcome, meta=meta, entity=entity, changes=changes)

    async def _record_failure(
        self, admin: AdminUser | None, action: str, meta: RequestMeta, *, account: str
    ) -> None:
        """Commit the audit entry, and warn the owner at the fifth failure in 15 minutes.
        An unknown account does the same work: its message finds nobody to email."""
        await self._record(admin, action, "failure", meta)
        await self.session.commit()
        failures = await self.limiter.count(FAILURE_ALERT, account)
        if failures == FAILURE_ALERT.limit:
            admin_id = admin.id if admin else new_id()
            await add_outbox_message(
                self.session, emails.FAILED_SIGN_INS, {"admin_id": str(admin_id)}
            )
            await self._commit_and_kick()

    def _accept_code(self, admin: AdminUser, secret: str, code: str) -> bool:
        """True for a code of a time step newer than the last one used, anywhere. The
        caller holds the lock on the admin, so one code cannot pass twice."""
        step = totp.matching_step(secret, code, self.services.clock.now())
        if step is None or (admin.totp_last_step is not None and step <= admin.totp_last_step):
            return False
        admin.totp_last_step = step
        return True

    def _recovery_hash(self, code: str) -> bytes:
        return keyed_hash(self.settings.session_token_key, "recovery", code)

    async def _replace_recovery_codes(self, admin: AdminUser, now: datetime) -> list[str]:
        """Ten new codes, to show once. The caller holds the lock on the admin."""
        codes = [new_recovery_code() for _ in range(RECOVERY_CODES)]
        await self.repo.delete_recovery_codes(admin.id)
        hashes = [self._recovery_hash(code) for code in codes]
        await self.repo.add_recovery_codes(admin.id, hashes, now)
        return codes

    async def _count_code(
        self, admin: AdminUser, meta: RequestMeta, *, recovery: bool = False
    ) -> str:
        """Count a code before it is checked. The subject to reset after a right one.
        Recovery codes are too long to guess, so they skip the account's limit: the owner
        can still sign in while someone else uses it up."""
        subject = f"{admin.id}|{meta.limit_ip}"
        await self.limiter.reserve_attempt(
            CODE_FAILURES, subject, free=CODE_FREE_FAILURES, max_failures=CODE_MAX_FAILURES
        )
        if not recovery:
            await self.limiter.hit(CODES_PER_ACCOUNT, str(admin.id))
        return subject
