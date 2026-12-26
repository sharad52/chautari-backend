"""My security: what a signed-in superadmin changes about their own access (F§13).

Each public method is one transaction with its audit entry. Lock order: admin, session.
"""

from datetime import timedelta
from uuid import UUID

from app.core import crypto, totp
from app.core.bff import RequestMeta
from app.core.errors import (
    ConflictError,
    ErrorCode,
    FieldError,
    ForbiddenError,
    NotFoundError,
    UnauthorizedError,
    ValidationFailedError,
)
from app.core.outbox import add_outbox_message
from app.modules.admins import emails
from app.modules.admins.actions import AdminActions
from app.modules.admins.limits import CODE_FAILURES, PASSWORD_FAILURES
from app.modules.admins.models import AdminSession, AdminUser
from app.modules.admins.sessions import CurrentAdmin
from app.modules.audit.service import Change

BREACHED_MESSAGE = "This password has appeared in a data breach. Choose a different one."

# An unconfirmed move to a new app lapses.
MOVE_LIFETIME = timedelta(minutes=10)


def _refused(path: str, code: str, message: str) -> ValidationFailedError:
    return ValidationFailedError(fields=[FieldError(path=path, code=code, message=message)])


class AdminSecurityService(AdminActions):
    async def _locked(self, current: CurrentAdmin) -> tuple[AdminUser, AdminSession]:
        """The admin and this session, locked. Refused if either ended meanwhile."""
        admin = await self.repo.by_id(current.admin.id, for_update=True)
        session = await self.repo.lock_session(current.session.id)
        if (
            admin is None
            or admin.status != "active"
            or session is None
            or session.revoked_at is not None
        ):
            raise UnauthorizedError(code=ErrorCode.SESSION_EXPIRED)
        return admin, session

    def _require_code(self, session: AdminSession) -> None:
        """The recent re-auth must have been a code: a stolen session and the password must
        not be enough to replace the second factor, nor to get recovery codes for it."""
        if session.reauth_method != "code":
            raise ForbiddenError(code=ErrorCode.REAUTH_REQUIRED)

    async def _refuse(
        self, admin: AdminUser, action: str, meta: RequestMeta, error: ValidationFailedError
    ) -> ValidationFailedError:
        """Leave an entry although nothing changes. Not a wrong secret: no alert."""
        await self._record(admin, action, "failure", meta)
        await self.session.commit()
        return error

    async def change_password(
        self, current: CurrentAdmin, current_password: str, new_password: str, meta: RequestMeta
    ) -> None:
        """The current password is the re-auth. Every other session ends."""
        action = "admin.password.change"
        incorrect = _refused("currentPassword", "incorrect", "This is not your current password.")
        subject = str(current.admin.id)
        await self.limiter.reserve_attempt(PASSWORD_FAILURES, subject)
        checked_hash = current.admin.password_hash
        if not await self.services.hasher.verify(checked_hash, current_password):
            await self._record_failure(current.admin, action, meta, account=current.admin.email)
            raise incorrect
        await self.limiter.reset(PASSWORD_FAILURES, subject)
        if new_password == current_password:
            reused = _refused("newPassword", "reused", "Choose a password you do not use now.")
            raise await self._refuse(current.admin, action, meta, reused)
        if await self.services.breach_checker.is_breached(new_password):
            breached = _refused("newPassword", "breached", BREACHED_MESSAGE)
            raise await self._refuse(current.admin, action, meta, breached)
        password_hash = await self.services.hasher.hash(new_password)
        admin, session = await self._locked(current)
        if admin.password_hash != checked_hash:  # changed during the check
            raise await self._refuse(admin, action, meta, incorrect)
        now = self.services.clock.now()
        admin.password_hash = password_hash
        admin.updated_at = now
        # A sign-in that got past the old password must start again too.
        await self.repo.delete_challenges(admin.id)
        await self.repo.revoke_sessions(
            admin.id, reason="password_change", now=now, keep=session.id
        )
        about = {"admin_id": str(admin.id)}
        await add_outbox_message(self.session, emails.PASSWORD_CHANGED_HERE, about)
        await self._record(admin, action, "success", meta)
        await self._commit_and_kick()

    async def new_recovery_codes(self, current: CurrentAdmin, meta: RequestMeta) -> list[str]:
        admin, session = await self._locked(current)
        self._require_code(session)
        codes = await self._replace_recovery_codes(admin, self.services.clock.now())
        about = {"admin_id": str(admin.id)}
        await add_outbox_message(self.session, emails.NEW_RECOVERY_CODES, about)
        await self._record(admin, "admin.recovery_codes.new", "success", meta)
        await self._commit_and_kick()
        return codes

    async def list_sessions(self, current: CurrentAdmin) -> list[AdminSession]:
        return await self.sessions.open_of(current.admin.id)

    async def end_session(self, current: CurrentAdmin, session_id: UUID, meta: RequestMeta) -> None:
        """One of the admin's own. The current one ends by logging out."""
        admin, this = await self._locked(current)
        if session_id == this.id:
            raise ConflictError(code=ErrorCode.INVALID_STATE)
        if session_id not in {item.id for item in await self.sessions.open_of(admin.id)}:
            raise NotFoundError
        now = self.services.clock.now()
        await self.repo.revoke_session(session_id, reason="ended_by_admin", now=now)
        entity = ("session", str(session_id))
        await self._record(admin, "admin.session.revoke", "success", meta, entity=entity)
        await self.session.commit()

    async def end_other_sessions(self, current: CurrentAdmin, meta: RequestMeta) -> None:
        admin, this = await self._locked(current)
        others = len(await self.sessions.open_of(admin.id)) - 1
        now = self.services.clock.now()
        await self.repo.revoke_sessions(admin.id, reason="ended_by_admin", now=now, keep=this.id)
        changes = [Change("sessionsSignedOut", None, others)]
        await self._record(admin, "admin.session.revoke_others", "success", meta, changes=changes)
        await self.session.commit()

    async def start_new_authenticator(
        self, current: CurrentAdmin, meta: RequestMeta
    ) -> tuple[str, str]:
        """A new secret and its QR code text, shown once. The current app stays valid until
        the new one is confirmed. The caller has checked that the re-auth is recent."""
        admin, session = await self._locked(current)
        self._require_code(session)
        secret = totp.new_secret()
        admin.new_totp_secret = crypto.encrypt(self.settings.mfa_encryption_key, secret)
        admin.new_totp_expires_at = self.services.clock.now() + MOVE_LIFETIME
        await self._record(admin, "admin.mfa.rotate.start", "success", meta)
        await self.session.commit()
        return secret, totp.uri(secret, admin.email)

    async def confirm_new_authenticator(
        self, current: CurrentAdmin, code: str, meta: RequestMeta
    ) -> None:
        """A code of the new app finishes the move: the old app stops working."""
        action = "admin.mfa.rotate.confirm"
        admin, _ = await self._locked(current)
        now = self.services.clock.now()
        waiting, lapses = admin.new_totp_secret, admin.new_totp_expires_at
        if waiting is None or lapses is None or lapses <= now:
            raise ConflictError(code=ErrorCode.INVALID_STATE)
        subject = await self._count_code(admin, meta)
        # Steps used with the old app do not matter: this secret has never been used.
        step = totp.matching_step(
            crypto.decrypt(self.settings.mfa_encryption_key, waiting), code, now
        )
        if step is None:
            await self._record_failure(admin, action, meta, account=admin.email)
            raise _refused("code", "incorrect", "This is not a code of the new app.")
        await self.limiter.reset(CODE_FAILURES, subject)
        admin.totp_secret = waiting
        admin.totp_last_step = step
        admin.new_totp_secret = None
        admin.new_totp_expires_at = None
        admin.updated_at = now
        about = {"admin_id": str(admin.id)}
        await add_outbox_message(self.session, emails.NEW_AUTHENTICATOR, about)
        await self._record(admin, action, "success", meta)
        await self._commit_and_kick()
