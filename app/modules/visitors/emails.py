"""Visitor emails, sent by the outbox relay after the request has committed.

Tokens are made here, in the worker, so a raw token exists only in the email.
Each handler re-reads the visitor and sends nothing if the email no longer
applies (verified already, disabled, deleted). Handlers that make a token lock
the visitor first, the order every request uses, so they cannot deadlock.
"""

from datetime import timedelta
from uuid import UUID

from app.core.mail import EmailMessage
from app.core.outbox import OutboxContext, register_handler
from app.core.security import TokenPrefix, hash_token, new_token
from app.modules.visitors.models import Visitor
from app.modules.visitors.repository import VisitorRepository

VERIFY_EMAIL = "visitor.verify_email"
ACCOUNT_EXISTS = "visitor.account_exists"
RESEND_VERIFICATION = "visitor.resend_verification"
NEW_DEVICE = "visitor.new_device"
FORGOT_PASSWORD = "visitor.forgot_password"  # noqa: S105  # a message kind
PASSWORD_CHANGED = "visitor.password_changed"  # noqa: S105  # a message kind

VERIFY_LIFETIME = timedelta(hours=24)
RESET_LIFETIME = timedelta(minutes=30)


def _active(visitor: Visitor | None) -> bool:
    return visitor is not None and visitor.status == "active" and visitor.deleted_at is None


def _greeting(visitor: Visitor) -> str:
    """No name until the address is verified: anyone can type any name with someone
    else's address, and our email would carry their text."""
    return "Namaste," if visitor.email_verified_at is None else f"Namaste {visitor.full_name},"


async def _send_verification(ctx: OutboxContext, repo: VisitorRepository, visitor: Visitor) -> None:
    if not _active(visitor) or visitor.email_verified_at is not None:
        return
    now = ctx.clock.now()
    token = new_token(TokenPrefix.VERIFY_EMAIL)
    await repo.supersede_action_tokens(visitor.id, "verify_email", now)
    await repo.add_action_token(
        visitor_id=visitor.id,
        purpose="verify_email",
        token_hash=hash_token(token),
        expires_at=now + VERIFY_LIFETIME,
        now=now,
    )
    link = f"{ctx.settings.frontend_url}/verify-email#token={token}"
    await ctx.mailer.send(
        EmailMessage(
            to=visitor.email,
            subject="Confirm your email address",
            text=(
                f"{_greeting(visitor)}\n\n"
                "Confirm your email address to finish creating your Chautari account:\n\n"
                f"{link}\n\n"
                "The link works once and expires in 24 hours. "
                "If you did not sign up, ignore this email.\n"
            ),
        )
    )


async def verify_email(ctx: OutboxContext, payload: dict[str, str]) -> None:
    repo = VisitorRepository(ctx.session)
    visitor = await repo.by_id(UUID(payload["visitor_id"]), for_update=True)
    if visitor is not None:
        await _send_verification(ctx, repo, visitor)


async def resend_verification(ctx: OutboxContext, payload: dict[str, str]) -> None:
    repo = VisitorRepository(ctx.session)
    visitor = await repo.by_email(payload["email"], for_update=True)
    if visitor is not None:
        await _send_verification(ctx, repo, visitor)


async def account_exists(ctx: OutboxContext, payload: dict[str, str]) -> None:
    visitor = await VisitorRepository(ctx.session).by_id(UUID(payload["visitor_id"]))
    if visitor is None or not _active(visitor):
        return
    base = ctx.settings.frontend_url
    await ctx.mailer.send(
        EmailMessage(
            to=visitor.email,
            subject="You already have a Chautari account",
            text=(
                f"{_greeting(visitor)}\n\n"
                "Someone tried to sign up with this email address, "
                "but it already has an account.\n\n"
                f"Log in: {base}/login\n"
                f"Forgot your password? {base}/forgot-password\n\n"
                "If this was not you, you can ignore this email.\n"
            ),
        )
    )


async def new_device(ctx: OutboxContext, payload: dict[str, str]) -> None:
    """Names the time, the browser and the network (IP prefix), never the full IP."""
    repo = VisitorRepository(ctx.session)
    visitor = await repo.by_id(UUID(payload["visitor_id"]))
    session = await repo.session_by_id(UUID(payload["session_id"]))
    if not _active(visitor) or session is None or visitor is None:
        return
    when = session.created_at.strftime("%d %B %Y, %H:%M UTC")
    await ctx.mailer.send(
        EmailMessage(
            to=visitor.email,
            subject="New sign-in to your Chautari account",
            text=(
                f"{_greeting(visitor)}\n\n"
                "Your account was just signed in to from a new device.\n\n"
                f"When: {when}\n"
                f"Browser: {session.user_agent or 'unknown'}\n"
                f"Network: {session.ip_prefix}\n\n"
                "If this was you, there is nothing to do. If not, reset your password "
                "now, which also signs out every device: "
                f"{ctx.settings.frontend_url}/forgot-password\n"
            ),
        )
    )


async def forgot_password(ctx: OutboxContext, payload: dict[str, str]) -> None:
    repo = VisitorRepository(ctx.session)
    visitor = await repo.by_email(payload["email"], for_update=True)
    if visitor is None or not _active(visitor):
        return
    now = ctx.clock.now()
    token = new_token(TokenPrefix.RESET_PASSWORD)
    await repo.supersede_action_tokens(visitor.id, "reset_password", now)
    await repo.add_action_token(
        visitor_id=visitor.id,
        purpose="reset_password",
        token_hash=hash_token(token),
        expires_at=now + RESET_LIFETIME,
        now=now,
    )
    link = f"{ctx.settings.frontend_url}/reset-password#token={token}"
    await ctx.mailer.send(
        EmailMessage(
            to=visitor.email,
            subject="Reset your Chautari password",
            text=(
                f"{_greeting(visitor)}\n\n"
                "Choose a new password for your Chautari account:\n\n"
                f"{link}\n\n"
                "The link works once and expires in 30 minutes. "
                "If you did not ask for it, ignore this email: your password stays the same.\n"
            ),
        )
    )


async def password_changed(ctx: OutboxContext, payload: dict[str, str]) -> None:
    visitor = await VisitorRepository(ctx.session).by_id(UUID(payload["visitor_id"]))
    if visitor is None or not _active(visitor):
        return
    await ctx.mailer.send(
        EmailMessage(
            to=visitor.email,
            subject="Your Chautari password was changed",
            text=(
                f"{_greeting(visitor)}\n\n"
                "The password of your Chautari account was just changed, "
                "and your other devices were signed out.\n\n"
                "If this was you, there is nothing to do. If not, reset it now: "
                f"{ctx.settings.frontend_url}/forgot-password\n"
            ),
        )
    )


register_handler(VERIFY_EMAIL, verify_email)
register_handler(ACCOUNT_EXISTS, account_exists)
register_handler(RESEND_VERIFICATION, resend_verification)
register_handler(NEW_DEVICE, new_device)
register_handler(FORGOT_PASSWORD, forgot_password)
register_handler(PASSWORD_CHANGED, password_changed)
