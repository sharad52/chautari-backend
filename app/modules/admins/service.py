"""Superadmin sign-in. Each public method is one transaction with its audit entry.

A failure is recorded and committed before the error is raised, so the entry stays.
Lock order: admin, challenge, session.
"""

from datetime import timedelta
from typing import Literal

from saq import Queue
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.bff import RequestMeta
from app.core.config import Settings
from app.core.errors import ErrorCode, UnauthorizedError
from app.core.ids import new_id
from app.core.outbox import add_outbox_message, kick_relay
from app.core.ratelimit import RateLimiter
from app.core.security import TokenPrefix, hash_token, ip_prefix, new_token
from app.core.services import Services
from app.modules.admins import emails
from app.modules.admins.limits import FAILURE_ALERT, LOGIN_FAILURES, LOGIN_IP, LOGIN_NETWORK
from app.modules.admins.models import AdminMfaChallenge, AdminUser
from app.modules.admins.repository import AdminRepository
from app.modules.audit.service import SYSTEM, Actor, AuditService

CHALLENGE_LIFETIME = timedelta(minutes=5)


def actor_of(admin: AdminUser) -> Actor:
    return Actor("admin", admin.id, admin.name)


class AdminAuthService:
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

    async def _commit_and_kick(self) -> None:
        await self.session.commit()
        await kick_relay(self.queue)

    async def _record(
        self,
        admin: AdminUser | None,
        action: str,
        outcome: Literal["success", "failure"],
        meta: RequestMeta,
    ) -> None:
        await self.audit.record(actor_of(admin) if admin else SYSTEM, action, outcome, meta=meta)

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

    async def login(
        self, email: str, password: str, meta: RequestMeta
    ) -> tuple[str, AdminMfaChallenge, AdminUser]:
        """Check the password. The result is only a challenge for the second factor.

        Every failure looks the same (SA-03): wrong password, unknown email, disabled
        account and a visitor's email all run Argon2 and answer invalid_credentials."""
        failure_subject = f"{email}|{meta.limit_ip}"
        await self.limiter.hit(LOGIN_IP, meta.limit_ip)
        await self.limiter.hit(LOGIN_NETWORK, ip_prefix(meta.client_ip))
        await self.limiter.reserve_attempt(LOGIN_FAILURES, failure_subject)
        hasher = self.services.hasher
        admin = await self.repo.by_email(email)
        checked_hash = admin.password_hash if admin else None
        matches = await hasher.verify(checked_hash, password)
        if admin is None or checked_hash is None or not matches or admin.status != "active":
            await self._record_failure(admin, "admin.login", meta, account=email)
            raise UnauthorizedError(code=ErrorCode.INVALID_CREDENTIALS)
        await self.limiter.reset(LOGIN_FAILURES, failure_subject)
        new_hash = await hasher.hash(password) if hasher.needs_rehash(checked_hash) else None
        # Hashing takes long enough for a command to reset or disable the account meanwhile.
        locked = await self.repo.by_id(admin.id, for_update=True)
        if locked is None or locked.status != "active" or locked.password_hash != checked_hash:
            await self._record_failure(locked, "admin.login", meta, account=email)
            raise UnauthorizedError(code=ErrorCode.INVALID_CREDENTIALS)
        now = self.services.clock.now()
        if new_hash is not None:
            locked.password_hash = new_hash
        await self.repo.delete_challenges(locked.id, expired_at=now)
        token = new_token(TokenPrefix.ADMIN_CHALLENGE)
        challenge = await self.repo.add_challenge(
            admin_id=locked.id,
            token_hash=hash_token(token),
            now=now,
            expires_at=now + CHALLENGE_LIFETIME,
        )
        await self._record(locked, "admin.login", "success", meta)
        await self.session.commit()
        return token, challenge, locked
