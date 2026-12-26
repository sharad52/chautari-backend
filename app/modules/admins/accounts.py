"""Creating and resetting superadmins (SA-01, SA-07, SA-12).

Only the commands in `commands.py` call this: no HTTP endpoint may. Each method is
one transaction with its audit entry.
"""

from datetime import datetime, timedelta
from typing import Any

from pydantic import TypeAdapter, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.outbox import add_outbox_message
from app.core.schemas import Email, FullName, NewPassword
from app.core.services import Services
from app.modules.admins import emails
from app.modules.admins.models import AdminUser
from app.modules.admins.repository import AdminRepository
from app.modules.audit.service import SYSTEM, AuditService

ENROLMENT_WINDOW = timedelta(hours=24)


class AccountError(Exception):
    """A refusal to show to the person at the command line."""


def _checked(kind: Any, value: str) -> str:
    try:
        checked: str = TypeAdapter(kind).validate_python(value)
    except ValidationError as exc:
        raise AccountError(exc.errors()[0]["msg"]) from None
    return checked


class AdminAccountService:
    def __init__(self, session: AsyncSession, services: Services) -> None:
        self.session = session
        self.services = services
        self.repo = AdminRepository(session)
        self.audit = AuditService(session, services.clock)

    async def _hash(self, password: str) -> str:
        _checked(NewPassword, password)
        if await self.services.breach_checker.is_breached(password):
            msg = "This password has appeared in a data breach. Choose a different one."
            raise AccountError(msg)
        return await self.services.hasher.hash(password)

    async def _locked(self, email: str) -> AdminUser:
        admin = await self.repo.by_email(_checked(Email, email), for_update=True)
        if admin is None:
            msg = "No superadmin has this email."
            raise AccountError(msg)
        return admin

    async def _finish(self, action: str, admin_id: object) -> None:
        await self.audit.record(
            SYSTEM, action, "success", meta=None, entity=("admin", str(admin_id))
        )
        await self.session.commit()

    async def _end_sign_ins(self, admin: AdminUser, reason: str, now: datetime) -> None:
        await self.repo.delete_challenges(admin.id)
        await self.repo.revoke_sessions(admin.id, reason=reason, now=now)

    async def create(self, email: str, name: str, password: str) -> None:
        now = self.services.clock.now()
        admin_id = await self.repo.insert_if_absent(
            email=_checked(Email, email),
            name=_checked(FullName, name),
            password_hash=await self._hash(password),
            enrolment_expires_at=now + ENROLMENT_WINDOW,
            created_at=now,
            updated_at=now,
        )
        if admin_id is None:
            msg = "A superadmin with this email already exists."
            raise AccountError(msg)
        await self._finish("admin.create", admin_id)

    async def reset_password(self, email: str, password: str) -> None:
        password_hash = await self._hash(password)
        admin = await self._locked(email)
        now = self.services.clock.now()
        admin.password_hash = password_hash
        admin.updated_at = now
        await self._end_sign_ins(admin, "password_reset", now)
        await add_outbox_message(self.session, emails.PASSWORD_CHANGED, {"admin_id": str(admin.id)})
        await self._finish("admin.password.reset", admin.id)

    async def reset_mfa(self, email: str) -> None:
        admin = await self._locked(email)
        now = self.services.clock.now()
        admin.totp_secret = None
        admin.totp_last_step = None
        admin.new_totp_secret = None
        admin.new_totp_expires_at = None
        admin.mfa_enrolled_at = None
        admin.enrolment_expires_at = now + ENROLMENT_WINDOW
        admin.updated_at = now
        await self.repo.delete_recovery_codes(admin.id)
        await self._end_sign_ins(admin, "mfa_reset", now)
        await add_outbox_message(self.session, emails.MFA_RESET, {"admin_id": str(admin.id)})
        await self._finish("admin.mfa.reset", admin.id)

    async def disable(self, email: str, *, force: bool) -> None:
        active = await self.repo.lock_active()
        admin = await self._locked(email)
        if not force and [other.id for other in active] == [admin.id]:
            msg = "This is the last active superadmin. Use --force to disable it anyway."
            raise AccountError(msg)
        now = self.services.clock.now()
        admin.status = "disabled"
        admin.new_totp_secret = None
        admin.new_totp_expires_at = None
        admin.updated_at = now
        await self._end_sign_ins(admin, "disabled", now)
        await self._finish("admin.disable", admin.id)
