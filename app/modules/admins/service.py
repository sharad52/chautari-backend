"""Superadmin sign-in. Each public method is one transaction with its audit entry.

A failure is recorded and committed before the error is raised, so the entry stays.
Lock order: admin, challenge, session.
"""

import secrets
from datetime import datetime, timedelta
from typing import Any, Literal

from saq import Queue
from sqlalchemy.ext.asyncio import AsyncSession

from app.core import crypto, totp
from app.core.bff import RequestMeta
from app.core.config import Settings
from app.core.errors import ErrorCode, ForbiddenError, UnauthorizedError
from app.core.ids import new_id
from app.core.outbox import add_outbox_message, kick_relay
from app.core.ratelimit import RateLimiter
from app.core.security import (
    IssuedTokens,
    TokenPrefix,
    hash_token,
    ip_prefix,
    keyed_hash,
    new_token,
)
from app.core.services import Services
from app.modules.admins import emails
from app.modules.admins.limits import (
    CODE_FAILURES,
    CODE_FREE_FAILURES,
    CODE_MAX_FAILURES,
    CODES_PER_ACCOUNT,
    FAILURE_ALERT,
    LOGIN_FAILURES,
    LOGIN_IP,
    LOGIN_NETWORK,
    MFA_IP,
    REAUTH_FAILURES,
    REFRESH_IP,
)
from app.modules.admins.models import AdminMfaChallenge, AdminUser
from app.modules.admins.repository import AdminRepository
from app.modules.admins.sessions import AdminSessionService, CurrentAdmin, RefreshReusedError
from app.modules.audit.service import SYSTEM, Actor, AuditService

CHALLENGE_LIFETIME = timedelta(minutes=5)
REAUTH_LIFETIME = timedelta(minutes=5)
CODES_PER_CHALLENGE = 5
RECOVERY_CODES = 10
RECOVERY_ALPHABET = "ABCDEFGHIJKLMNOPQRSTUVWXYZ23456789"


def new_recovery_code() -> str:
    letters = "".join(secrets.choice(RECOVERY_ALPHABET) for _ in range(10))
    return f"{letters[:5]}-{letters[5:]}"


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
        self.sessions = AdminSessionService(self.repo, settings, services.clock)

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

    async def _challenge(self, token: str) -> tuple[AdminMfaChallenge, AdminUser]:
        """The challenge this token names and its admin, both locked, if it still counts."""
        if not token.startswith(TokenPrefix.ADMIN_CHALLENGE.value):
            raise UnauthorizedError
        token_hash = hash_token(token)
        found = await self.repo.challenge(token_hash)
        if found is None:
            raise UnauthorizedError
        admin = await self.repo.by_id(found.admin_id, for_update=True)
        challenge = await self.repo.challenge(token_hash, for_update=True)
        if (
            admin is None
            or admin.status != "active"
            or challenge is None
            or challenge.used_at is not None
            or challenge.attempts >= CODES_PER_CHALLENGE
            or challenge.expires_at <= self.services.clock.now()
        ):
            raise UnauthorizedError
        return challenge, admin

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

    async def _sign_in(
        self, admin: AdminUser, challenge: AdminMfaChallenge, meta: RequestMeta
    ) -> IssuedTokens:
        now = self.services.clock.now()
        challenge.used_at = now
        challenge.pending_secret = None
        session, tokens = await self.sessions.create(admin, meta)
        admin.last_login_at = now
        admin.updated_at = now
        if await self.repo.is_new_device(session):
            await add_outbox_message(
                self.session, emails.NEW_DEVICE, {"session_id": str(session.id)}
            )
        return tokens

    async def _wrong_code(
        self, admin: AdminUser, challenge: AdminMfaChallenge, action: str, meta: RequestMeta
    ) -> UnauthorizedError:
        challenge.attempts += 1
        await self._record_failure(admin, action, meta, account=admin.email)
        return UnauthorizedError(code=ErrorCode.INVALID_MFA_CODE)

    async def verify(
        self, token: str, code: str | None, recovery_code: str | None, meta: RequestMeta
    ) -> tuple[AdminUser, IssuedTokens]:
        """Exchange the challenge and exactly one kind of code for a session."""
        await self.limiter.hit(MFA_IP, meta.limit_ip)
        challenge, admin = await self._challenge(token)
        if admin.totp_secret is None:
            raise ForbiddenError
        subject = await self._count_code(admin, meta, recovery=code is None)
        action = "admin.mfa" if code is not None else "admin.mfa.recovery_code"
        if code is not None:
            secret = crypto.decrypt(self.settings.mfa_encryption_key, admin.totp_secret)
            accepted = self._accept_code(admin, secret, code)
        else:
            code_hash = self._recovery_hash(recovery_code or "")
            accepted = await self.repo.use_recovery_code(admin.id, code_hash)
        if not accepted:
            raise await self._wrong_code(admin, challenge, action, meta)
        await self.limiter.reset(CODE_FAILURES, subject)
        if code is None:
            await add_outbox_message(
                self.session, emails.RECOVERY_CODE_USED, {"admin_id": str(admin.id)}
            )
        tokens = await self._sign_in(admin, challenge, meta)
        await self._record(admin, action, "success", meta)
        await self._commit_and_kick()
        return admin, tokens

    def _check_enrolment_open(self, admin: AdminUser) -> None:
        closes = admin.enrolment_expires_at
        if admin.mfa_enrolled or closes is None or closes <= self.services.clock.now():
            raise ForbiddenError

    async def start_enrolment(self, token: str, meta: RequestMeta) -> tuple[str, str]:
        """A new secret and its QR code text. It counts only once a code confirms it."""
        await self.limiter.hit(MFA_IP, meta.limit_ip)
        challenge, admin = await self._challenge(token)
        self._check_enrolment_open(admin)
        secret = totp.new_secret()
        challenge.pending_secret = crypto.encrypt(self.settings.mfa_encryption_key, secret)
        await self.session.commit()
        return secret, totp.uri(secret, admin.email)

    async def confirm_enrolment(
        self, token: str, code: str, meta: RequestMeta
    ) -> tuple[AdminUser, IssuedTokens, list[str]]:
        """Sign in for the first time. The recovery codes are shown now and never again."""
        await self.limiter.hit(MFA_IP, meta.limit_ip)
        challenge, admin = await self._challenge(token)
        self._check_enrolment_open(admin)
        pending = challenge.pending_secret
        if pending is None:
            raise ForbiddenError
        subject = await self._count_code(admin, meta)
        secret = crypto.decrypt(self.settings.mfa_encryption_key, pending)
        if not self._accept_code(admin, secret, code):
            raise await self._wrong_code(admin, challenge, "admin.mfa.enrol", meta)
        await self.limiter.reset(CODE_FAILURES, subject)
        now = self.services.clock.now()
        admin.totp_secret = pending
        admin.mfa_enrolled_at = now
        admin.enrolment_expires_at = None
        codes = [new_recovery_code() for _ in range(RECOVERY_CODES)]
        await self.repo.delete_recovery_codes(admin.id)
        await self.repo.add_recovery_codes(
            admin.id, [self._recovery_hash(recovery_code) for recovery_code in codes], now
        )
        tokens = await self._sign_in(admin, challenge, meta)
        await add_outbox_message(self.session, emails.MFA_ENROLLED, {"admin_id": str(admin.id)})
        await self._record(admin, "admin.mfa.enrol", "success", meta)
        await self._commit_and_kick()
        return admin, tokens, codes

    async def refresh(self, refresh_token: str, meta: RequestMeta) -> IssuedTokens:
        await self.limiter.hit(REFRESH_IP, meta.limit_ip)
        try:
            tokens = await self.sessions.rotate(refresh_token)
        except RefreshReusedError as reuse:
            now = self.services.clock.now()
            await self.repo.revoke_session(reuse.session.id, reason="refresh_reuse", now=now)
            await self._record(reuse.admin, "admin.session.refresh_reuse", "failure", meta)
            await self.session.commit()
            raise
        await self.session.commit()
        return tokens

    async def logout(self, refresh_token: str, meta: RequestMeta) -> None:
        """End the session this refresh token belongs to. Holding the token is the proof,
        so logging out also works once the access token has expired."""
        _, session, admin = await self.sessions.by_refresh_token(refresh_token)
        now = self.services.clock.now()
        if await self.repo.revoke_session(session.id, reason="logout", now=now):
            await self._record(admin, "admin.logout", "success", meta)
        await self.session.commit()

    async def session_limits(self, current: CurrentAdmin) -> dict[str, Any]:
        """What /me adds, so the client can warn before the session ends."""
        until = current.session.reauth_until
        valid = until is not None and until > self.services.clock.now()
        return {
            "idle_expires_at": self.sessions.idle_expires_at(current.session),
            "absolute_expires_at": current.session.absolute_expires_at,
            "reauth_until": until if valid else None,
            "recovery_codes_left": await self.repo.count_recovery_codes(current.admin.id),
        }

    async def reauth(
        self, current: CurrentAdmin, password: str | None, code: str | None, meta: RequestMeta
    ) -> datetime:
        """Confirm who is at the keyboard, by exactly one of password and code. Valid for
        five minutes, on this session only."""
        subject = str(current.session.id)
        await self.limiter.reserve_attempt(REAUTH_FAILURES, subject)
        checked_hash = current.admin.password_hash
        if password is not None:
            proven = await self.services.hasher.verify(checked_hash, password)
        else:
            await self.limiter.hit(CODES_PER_ACCOUNT, str(current.admin.id))
            proven = True
        admin = await self.repo.by_id(current.admin.id, for_update=True)
        session = await self.repo.lock_session(current.session.id)
        if (  # a command may have reset or disabled the account during the password check
            admin is None
            or admin.status != "active"
            or admin.password_hash != checked_hash
            or session is None
            or session.revoked_at is not None
        ):
            raise UnauthorizedError(code=ErrorCode.SESSION_EXPIRED)
        if code is not None:
            proven = admin.totp_secret is not None and self._accept_code(
                admin, crypto.decrypt(self.settings.mfa_encryption_key, admin.totp_secret), code
            )
        if not proven:
            await self._record_failure(admin, "admin.reauth", meta, account=admin.email)
            wrong = ErrorCode.INVALID_CREDENTIALS if code is None else ErrorCode.INVALID_MFA_CODE
            raise UnauthorizedError(code=wrong)
        await self.limiter.reset(REAUTH_FAILURES, subject)
        until = self.services.clock.now() + REAUTH_LIFETIME
        session.reauth_until = until
        session.reauth_method = "password" if code is None else "code"
        await self._record(admin, "admin.reauth", "success", meta)
        await self.session.commit()
        return until
