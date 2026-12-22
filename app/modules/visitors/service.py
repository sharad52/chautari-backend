"""Visitor account flows. Each public method is one transaction: it commits, then
nudges the outbox relay.

Responses and timing must not reveal whether an email has an account (VA-05):
signup does the same work (breach check, Argon2 hash, one insert attempt, one
outbox message) for new and known emails, and resend always writes one outbox
message, leaving the lookup to the worker.
"""

from typing import Any

from saq import Queue
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.bff import RequestMeta
from app.core.config import Settings
from app.core.errors import ErrorCode, FieldError, UnauthorizedError, ValidationFailedError
from app.core.outbox import add_outbox_message, kick_relay
from app.core.ratelimit import RateLimiter
from app.core.security import TokenPrefix, hash_token, ip_prefix
from app.core.services import Services
from app.modules.visitors import emails
from app.modules.visitors.limits import (
    EMAIL_SEND_PER_EMAIL,
    EMAIL_SEND_PER_IP,
    LOGIN_FAILURES,
    LOGIN_IP,
    LOGIN_NETWORK,
    REFRESH_IP,
    TOKEN_IP,
)
from app.modules.visitors.models import Visitor
from app.modules.visitors.repository import VisitorRepository
from app.modules.visitors.schemas import SignupIn
from app.modules.visitors.sessions import CurrentVisitor, IssuedTokens, SessionService

BREACHED = FieldError(
    path="password",
    code="breached",
    message="This password has appeared in a data breach. Choose a different one.",
)


class VisitorAuthService:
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
        self.repo = VisitorRepository(session)
        self.sessions = SessionService(self.repo, settings, services.clock)

    async def _commit_and_kick(self) -> None:
        await self.session.commit()
        await kick_relay(self.queue)

    async def _email_send_limits(self, endpoint: str, email: str, meta: RequestMeta) -> None:
        await self.limiter.hit(EMAIL_SEND_PER_IP, f"{endpoint}|{meta.client_ip}")
        await self.limiter.hit(EMAIL_SEND_PER_EMAIL, f"{endpoint}|{email}")

    async def _reject_breached(self, password: str) -> None:
        if await self.services.breach_checker.is_breached(password):
            raise ValidationFailedError(fields=[BREACHED])

    async def signup(self, data: SignupIn, meta: RequestMeta) -> None:
        await self._email_send_limits("signup", data.email, meta)
        await self._reject_breached(data.password)
        password_hash = await self.services.hasher.hash(data.password)
        now = self.services.clock.now()
        fields: dict[str, Any] = {
            "email": data.email,
            "full_name": data.full_name,
            "phone": data.phone,
            "country": data.country,
            "password_hash": password_hash,
            "terms_version": data.terms_version,
            "terms_accepted_at": now,
            "created_at": now,
            "updated_at": now,
        }
        new_id = await self.repo.insert_if_absent(**fields)
        if new_id is not None:
            await add_outbox_message(self.session, emails.VERIFY_EMAIL, {"visitor_id": str(new_id)})
        else:
            existing = await self.repo.by_email(data.email)
            if existing is not None:
                await add_outbox_message(
                    self.session, emails.ACCOUNT_EXISTS, {"visitor_id": str(existing.id)}
                )
        await self._commit_and_kick()

    async def verify_email(self, token: str, meta: RequestMeta) -> tuple[Visitor, IssuedTokens]:
        await self.limiter.hit(TOKEN_IP, f"verify|{meta.client_ip}")
        if not token.startswith(TokenPrefix.VERIFY_EMAIL.value):
            raise UnauthorizedError
        now = self.services.clock.now()
        row = await self.repo.action_token_for_update(hash_token(token), "verify_email")
        if row is None or row.used_at or row.superseded_at or row.expires_at <= now:
            raise UnauthorizedError
        visitor = await self.repo.by_id(row.visitor_id, for_update=True)
        if visitor is None or visitor.status != "active" or visitor.deleted_at is not None:
            raise UnauthorizedError
        row.used_at = now
        if visitor.email_verified_at is None:
            visitor.email_verified_at = now
        visitor.last_login_at = now
        visitor.updated_at = now
        _, tokens = await self.sessions.create(visitor, meta)
        await self.session.commit()
        return visitor, tokens

    async def resend_verification(self, email: str, meta: RequestMeta) -> None:
        await self._email_send_limits("resend", email, meta)
        await add_outbox_message(self.session, emails.RESEND_VERIFICATION, {"email": email})
        await self._commit_and_kick()

    async def login(
        self, email: str, password: str, meta: RequestMeta
    ) -> tuple[Visitor, IssuedTokens]:
        """Every failure looks the same (VA-04): wrong password, unknown email,
        unverified, disabled or deleted all run Argon2 and answer invalid_credentials."""
        failure_subject = f"{email}|{meta.client_ip}"
        await self.limiter.check_blocked(LOGIN_FAILURES, failure_subject)
        await self.limiter.hit(LOGIN_IP, meta.client_ip)
        await self.limiter.hit(LOGIN_NETWORK, ip_prefix(meta.client_ip))
        visitor = await self.repo.by_email(email)
        matches = await self.services.hasher.verify(
            visitor.password_hash if visitor else None, password
        )
        if (
            visitor is None
            or not matches
            or visitor.email_verified_at is None
            or visitor.status != "active"
            or visitor.deleted_at is not None
            or visitor.password_hash is None
        ):
            await self.limiter.record_failure(LOGIN_FAILURES, failure_subject)
            raise UnauthorizedError(code=ErrorCode.INVALID_CREDENTIALS)
        await self.limiter.reset(LOGIN_FAILURES, failure_subject)
        now = self.services.clock.now()
        if self.services.hasher.needs_rehash(visitor.password_hash):
            visitor.password_hash = await self.services.hasher.hash(password)
        session, tokens = await self.sessions.create(visitor, meta)
        visitor.last_login_at = now
        visitor.updated_at = now
        if await self.repo.has_earlier_sessions(
            visitor.id, exclude=session.id
        ) and not await self.repo.has_seen_device(
            visitor.id, session.user_agent, session.ip_prefix, exclude=session.id
        ):
            await add_outbox_message(
                self.session,
                emails.NEW_DEVICE,
                {"visitor_id": str(visitor.id), "session_id": str(session.id)},
            )
        await self._commit_and_kick()
        return visitor, tokens

    async def refresh(self, refresh_token: str, meta: RequestMeta) -> IssuedTokens:
        await self.limiter.hit(REFRESH_IP, meta.client_ip)
        tokens = await self.sessions.rotate(refresh_token)
        await self.session.commit()
        return tokens

    async def logout(self, current: CurrentVisitor, refresh_token: str) -> None:
        """End the caller's session, and the refresh token's session if it is theirs.
        Someone else's token is ignored: the answer is 204 either way."""
        await self.sessions.revoke(current.session_id, "logout")
        if refresh_token.startswith(TokenPrefix.VISITOR_REFRESH.value):
            token = await self.repo.token_for_update(hash_token(refresh_token), "refresh")
            if token is not None and token.session_id != current.session_id:
                owner = await self.repo.session_by_id(token.session_id)
                if owner is not None and owner.visitor_id == current.visitor.id:
                    await self.sessions.revoke(owner.id, "logout")
        await self.session.commit()

    async def logout_all(self, current: CurrentVisitor) -> None:
        await self.sessions.revoke_all(current.visitor.id, "logout_all")
        await self.session.commit()
