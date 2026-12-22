"""Sending email. Only the worker sends; requests queue an outbox message instead."""

import email.message
from dataclasses import dataclass
from typing import Protocol

import aiosmtplib
import structlog

from app.core.config import Settings

SMTP_TIMEOUT_SECONDS = 10

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class EmailMessage:
    to: str
    subject: str
    text: str


class Mailer(Protocol):
    async def send(self, message: EmailMessage) -> None: ...


class SmtpMailer:
    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    async def send(self, message: EmailMessage) -> None:
        settings = self._settings
        mime = email.message.EmailMessage()
        mime["From"] = settings.mail_from
        mime["To"] = message.to
        mime["Subject"] = message.subject
        mime.set_content(message.text)
        await aiosmtplib.send(
            mime,
            hostname=settings.smtp_host,
            port=settings.smtp_port,
            username=settings.smtp_username or None,
            password=settings.smtp_password.get_secret_value() or None,
            start_tls=settings.smtp_security == "starttls",
            use_tls=settings.smtp_security == "tls",
            timeout=SMTP_TIMEOUT_SECONDS,
        )
        # Never the address or the body: they may hold personal data or a token.
        logger.info("email_sent")
