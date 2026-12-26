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
from app.core.outbox import add_outbox_message, delete_outbox_messages, kick_relay
from app.core.ratelimit import RateLimiter
from app.core.security import IssuedTokens, TokenPrefix, hash_token, ip_prefix
from app.core.services import Services
from app.modules.bookings.leaving import visitor_leaves
from app.modules.visitors import emails
from app.modules.visitors.limits import (
    EMAIL_SEND_NETWORK,
    EMAIL_SEND_PER_EMAIL,
    EMAIL_SEND_PER_IP,
    LOGIN_FAILURES,
    LOGIN_IP,
    LOGIN_NETWORK,
    PASSWORD_CONFIRM_FAILURES,
    REFRESH_IP,
    TOKEN_IP,
)
from app.modules.visitors.models import Visitor
from app.modules.visitors.repository import VisitorRepository
from app.modules.visitors.schemas import ProfileUpdateIn, SignupIn
from app.modules.visitors.sessions import CurrentVisitor, SessionService, is_active

BREACHED_MESSAGE = "This password has appeared in a data breach. Choose a different one."


def _login_subject(email: str, meta: RequestMeta) -> str:
    return f"{email}|{meta.limit_ip}"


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
        await self.limiter.hit(EMAIL_SEND_PER_IP, f"{endpoint}|{meta.limit_ip}")
        await self.limiter.hit(EMAIL_SEND_NETWORK, f"{endpoint}|{ip_prefix(meta.client_ip)}")
        await self.limiter.hit(EMAIL_SEND_PER_EMAIL, f"{endpoint}|{email}")

    async def _reject_breached(self, password: str, path: str = "password") -> None:
        if await self.services.breach_checker.is_breached(password):
            raise ValidationFailedError(
                fields=[FieldError(path=path, code="breached", message=BREACHED_MESSAGE)]
            )

    async def _use_action_token(self, token: str, prefix: TokenPrefix, purpose: str) -> Visitor:
        """Spend a single-use emailed token; its visitor, locked. The visitor row is locked
        before the token, the order every other flow uses, so they cannot deadlock."""
        if not token.startswith(prefix.value):
            raise UnauthorizedError
        token_hash = hash_token(token)
        found = await self.repo.action_token(token_hash, purpose)
        if found is None:
            raise UnauthorizedError
        visitor = await self.repo.by_id(found.visitor_id, for_update=True)
        row = await self.repo.action_token(token_hash, purpose, for_update=True)
        now = self.services.clock.now()
        if row is None or row.used_at or row.superseded_at or row.expires_at <= now:
            raise UnauthorizedError
        if visitor is None or not is_active(visitor):
            raise UnauthorizedError
        row.used_at = now
        return visitor

    async def _confirm_password(self, visitor: Visitor, password: str) -> None:
        """The signed-in visitor types their password again, with a delay after mistakes."""
        subject = str(visitor.id)
        await self.limiter.reserve_attempt(PASSWORD_CONFIRM_FAILURES, subject)
        if not await self.services.hasher.verify(visitor.password_hash, password):
            raise UnauthorizedError(code=ErrorCode.INVALID_CREDENTIALS)
        await self.limiter.reset(PASSWORD_CONFIRM_FAILURES, subject)

    async def _lock_unchanged(self, visitor: Visitor) -> Visitor:
        """Lock the visitor whose password was just checked. Refused if the password or the
        account changed meanwhile: hashing takes long enough for a reset to slip in."""
        checked_hash = visitor.password_hash
        locked = await self.repo.by_id(visitor.id, for_update=True)
        if locked is None or not is_active(locked) or locked.password_hash != checked_hash:
            raise UnauthorizedError(code=ErrorCode.INVALID_CREDENTIALS)
        return locked

    async def _set_password(self, visitor: Visitor, password_hash: str) -> None:
        now = self.services.clock.now()
        visitor.password_hash = password_hash
        visitor.updated_at = now
        await self.repo.supersede_action_tokens(visitor.id, "reset_password", now)
        await add_outbox_message(
            self.session, emails.PASSWORD_CHANGED, {"visitor_id": str(visitor.id)}
        )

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
        await self.limiter.hit(TOKEN_IP, f"verify|{meta.limit_ip}")
        visitor = await self._use_action_token(token, TokenPrefix.VERIFY_EMAIL, "verify_email")
        now = self.services.clock.now()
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
        failure_subject = _login_subject(email, meta)
        await self.limiter.hit(LOGIN_IP, meta.limit_ip)
        await self.limiter.hit(LOGIN_NETWORK, ip_prefix(meta.client_ip))
        await self.limiter.reserve_attempt(LOGIN_FAILURES, failure_subject)
        visitor = await self.repo.by_email(email)
        matches = await self.services.hasher.verify(
            visitor.password_hash if visitor else None, password
        )
        if (
            visitor is None
            or not matches
            or visitor.email_verified_at is None
            or not is_active(visitor)
            or visitor.password_hash is None
        ):
            raise UnauthorizedError(code=ErrorCode.INVALID_CREDENTIALS)
        await self.limiter.reset(LOGIN_FAILURES, failure_subject)
        new_hash = (
            await self.services.hasher.hash(password)
            if self.services.hasher.needs_rehash(visitor.password_hash)
            else None
        )
        visitor = await self._lock_unchanged(visitor)
        now = self.services.clock.now()
        if new_hash is not None:
            visitor.password_hash = new_hash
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
        await self.limiter.hit(REFRESH_IP, meta.limit_ip)
        tokens = await self.sessions.rotate(refresh_token)
        await self.session.commit()
        return tokens

    async def logout(self, refresh_token: str) -> None:
        """End the session this refresh token belongs to. Holding the token is the proof,
        so logging out also works once the access token has expired."""
        if not refresh_token.startswith(TokenPrefix.VISITOR_REFRESH.value):
            raise UnauthorizedError
        token = await self.repo.token_for_update(hash_token(refresh_token), "refresh")
        if token is None:
            raise UnauthorizedError
        await self.sessions.revoke(token.session_id, "logout")
        await self.session.commit()

    async def logout_all(self, current: CurrentVisitor) -> None:
        await self.sessions.revoke_all(current.visitor.id, "logout_all")
        await self.session.commit()

    async def forgot_password(self, email: str, meta: RequestMeta) -> None:
        """Always the same work here: the worker looks the account up (VA-05)."""
        await self._email_send_limits("forgot", email, meta)
        await add_outbox_message(self.session, emails.FORGOT_PASSWORD, {"email": email})
        await self._commit_and_kick()

    async def reset_password(self, token: str, password: str, meta: RequestMeta) -> None:
        await self.limiter.hit(TOKEN_IP, f"reset|{meta.limit_ip}")
        # Slow work first, so no row stays locked during it.
        await self._reject_breached(password)
        password_hash = await self.services.hasher.hash(password)
        visitor = await self._use_action_token(token, TokenPrefix.RESET_PASSWORD, "reset_password")
        if visitor.email_verified_at is None:  # the link proves they own the address
            visitor.email_verified_at = self.services.clock.now()
        await self._set_password(visitor, password_hash)
        await self.sessions.revoke_all(visitor.id, "password_reset")
        await self._commit_and_kick()
        # Wrong guesses are why people reset: let them in with the new password at once.
        await self.limiter.reset(LOGIN_FAILURES, _login_subject(visitor.email, meta))

    async def change_password(
        self, current: CurrentVisitor, current_password: str, new_password: str
    ) -> None:
        await self._confirm_password(current.visitor, current_password)
        await self._reject_breached(new_password, "newPassword")
        password_hash = await self.services.hasher.hash(new_password)
        visitor = await self._lock_unchanged(current.visitor)
        await self._set_password(visitor, password_hash)
        await self.sessions.revoke_all(visitor.id, "password_change", keep=current.session_id)
        await self._commit_and_kick()

    async def update_me(self, current: CurrentVisitor, data: ProfileUpdateIn) -> Visitor:
        # Locked and checked again, so an update cannot refill an account being deleted.
        visitor = await self.repo.by_id(current.visitor.id, for_update=True)
        if visitor is None or not is_active(visitor):
            raise UnauthorizedError(code=ErrorCode.SESSION_EXPIRED)
        visitor.full_name = data.full_name
        visitor.phone = data.phone
        visitor.country = data.country
        visitor.updated_at = self.services.clock.now()
        await self.session.commit()
        return visitor

    async def delete_me(self, current: CurrentVisitor, password: str) -> None:
        """Anonymise the visitor and sign them out everywhere (VA-09)."""
        await self._confirm_password(current.visitor, password)
        # Messages before the visitor: the worker locks them in that order.
        await delete_outbox_messages(self.session, {"email": current.visitor.email})
        visitor = await self._lock_unchanged(current.visitor)
        await self.sessions.revoke_all(visitor.id, "account_deleted")
        await visitor_leaves(self.session, self.services.clock, visitor.id)
        await self.repo.anonymise(visitor.id, self.services.clock.now())
        await self.session.commit()
