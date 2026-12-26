"""Emails that tell a superadmin about security events (F§4, F§5, SA-10).

Every one is a notice: no link signs anyone in or resets anything, because a
superadmin's password and authenticator are reset only on the server.
"""

from functools import partial
from uuid import UUID

from app.core.mail import EmailMessage
from app.core.outbox import OutboxContext, register_handler
from app.modules.admins.models import AdminSession, AdminUser

PASSWORD_CHANGED = "admin.password_changed"  # noqa: S105  # a message kind
PASSWORD_CHANGED_HERE = "admin.password_changed_here"  # noqa: S105
MFA_RESET = "admin.mfa_reset"
FAILED_SIGN_INS = "admin.failed_sign_ins"
MFA_ENROLLED = "admin.mfa_enrolled"
RECOVERY_CODE_USED = "admin.recovery_code_used"
NEW_RECOVERY_CODES = "admin.new_recovery_codes"
NEW_AUTHENTICATOR = "admin.new_authenticator"
NEW_DEVICE = "admin.new_device"

NOTICES = {
    PASSWORD_CHANGED: (
        "Your admin password was changed",
        "The password of your admin account was changed, and every session was ended.",
    ),
    PASSWORD_CHANGED_HERE: (
        "Your admin password was changed",
        "The password of your admin account was changed in the admin panel, and every other "
        "session was ended.",
    ),
    MFA_RESET: (
        "Your authenticator was reset",
        "The authenticator and recovery codes of your admin account were removed, and "
        "every session was ended. Set up a new authenticator within 24 hours.",
    ),
    MFA_ENROLLED: (
        "An authenticator was set up",
        "An authenticator app was set up for your admin account.",
    ),
    RECOVERY_CODE_USED: (
        "A recovery code was used",
        "Your admin account was signed in to with a recovery code. That code no longer works.",
    ),
    NEW_RECOVERY_CODES: (
        "New recovery codes for your admin account",
        "New recovery codes were made for your admin account. The old ones no longer work.",
    ),
    NEW_AUTHENTICATOR: (
        "Your admin account uses a new authenticator",
        "Your admin account was moved to a new authenticator app. The old one no longer works.",
    ),
    FAILED_SIGN_INS: (
        "Failed sign-ins to your admin account",
        "Someone entered a wrong password or code for your admin account five times "
        "within 15 minutes.",
    ),
}


async def send_notice(kind: str, ctx: OutboxContext, payload: dict[str, str]) -> None:
    admin = await ctx.session.get(AdminUser, UUID(payload["admin_id"]))
    if admin is None or admin.status != "active":
        return
    subject, what_happened = NOTICES[kind]
    await _send(ctx, admin, subject, what_happened)


async def new_device(ctx: OutboxContext, payload: dict[str, str]) -> None:
    """Names the time, the browser and the network (IP prefix), never the full IP."""
    session = await ctx.session.get(AdminSession, UUID(payload["session_id"]))
    admin = await ctx.session.get(AdminUser, session.admin_id) if session else None
    if session is None or admin is None or admin.status != "active":
        return
    when = session.created_at.strftime("%d %B %Y, %H:%M UTC")
    what_happened = (
        "Your admin account was just signed in to from a new device.\n\n"
        f"When: {when}\n"
        f"Browser: {session.user_agent or 'unknown'}\n"
        f"Network: {session.ip_prefix}"
    )
    await _send(ctx, admin, "New sign-in to your admin account", what_happened)


async def _send(ctx: OutboxContext, admin: AdminUser, subject: str, what_happened: str) -> None:
    await ctx.mailer.send(
        EmailMessage(
            to=admin.email,
            subject=subject,
            text=(
                f"Namaste {admin.name},\n\n{what_happened}\n\n"
                "If this was not you or your team, treat it as a break-in: disable the "
                "account on the server and check the audit log.\n"
            ),
        )
    )


for _kind in NOTICES:
    register_handler(_kind, partial(send_notice, _kind))
register_handler(NEW_DEVICE, new_device)
