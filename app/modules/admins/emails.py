"""Emails that tell a superadmin about security events (F§4, F§5, SA-10).

Every one is a notice: no link signs anyone in or resets anything, because a
superadmin's password and authenticator are reset only on the server.
"""

from functools import partial
from uuid import UUID

from app.core.mail import EmailMessage
from app.core.outbox import OutboxContext, register_handler
from app.modules.admins.models import AdminUser

PASSWORD_CHANGED = "admin.password_changed"  # noqa: S105  # a message kind
MFA_RESET = "admin.mfa_reset"
FAILED_SIGN_INS = "admin.failed_sign_ins"

NOTICES = {
    PASSWORD_CHANGED: (
        "Your admin password was changed",
        "The password of your admin account was changed, and every session was ended.",
    ),
    MFA_RESET: (
        "Your authenticator was reset",
        "The authenticator and recovery codes of your admin account were removed, and "
        "every session was ended. Set up a new authenticator within 24 hours.",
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
