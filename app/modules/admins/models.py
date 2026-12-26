"""Superadmins and how they sign in (SS-01, SA-02, SA-04, SA-06).

Nothing here is shared with visitors. Tokens and recovery codes are stored only as
hashes; the TOTP secret is encrypted, because the server must read it back.
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Integer,
    LargeBinary,
    String,
    Text,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.ids import new_id


def _timestamp(*, nullable: bool = False) -> Mapped[datetime]:
    return mapped_column(DateTime(timezone=True), nullable=nullable)


def _admin_id() -> Mapped[UUID]:
    return mapped_column(ForeignKey("admin_users.id", ondelete="RESTRICT"), index=True)


class AdminUser(Base):
    __tablename__ = "admin_users"
    __table_args__ = (
        CheckConstraint("email = lower(email)", name="email_lowercase"),
        CheckConstraint("status IN ('active', 'disabled')", name="status_known"),
        CheckConstraint(
            "(mfa_enrolled_at IS NULL) = (totp_secret IS NULL)", name="enrolled_with_secret"
        ),
        CheckConstraint(
            "(new_totp_secret IS NULL) = (new_totp_expires_at IS NULL)", name="new_secret_expires"
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=new_id)
    email: Mapped[str] = mapped_column(String(254), unique=True)
    name: Mapped[str] = mapped_column(String(80))
    password_hash: Mapped[str] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(10), server_default="active")
    totp_secret: Mapped[bytes | None] = mapped_column(LargeBinary)
    # The last time step accepted: this one and older ones are refused (replay).
    totp_last_step: Mapped[int | None] = mapped_column(BigInteger)
    # A move to a new app: encrypted, and without effect until one of its codes confirms it.
    new_totp_secret: Mapped[bytes | None] = mapped_column(LargeBinary)
    new_totp_expires_at: Mapped[datetime | None] = _timestamp(nullable=True)
    mfa_enrolled_at: Mapped[datetime | None] = _timestamp(nullable=True)
    enrolment_expires_at: Mapped[datetime | None] = _timestamp(nullable=True)
    created_at: Mapped[datetime] = _timestamp()
    updated_at: Mapped[datetime] = _timestamp()
    last_login_at: Mapped[datetime | None] = _timestamp(nullable=True)

    @property
    def mfa_enrolled(self) -> bool:
        return self.mfa_enrolled_at is not None


class AdminSession(Base):
    """One login: the family of tokens that refresh rotation produces."""

    __tablename__ = "admin_sessions"
    __table_args__ = (
        CheckConstraint("reauth_method IN ('password', 'code')", name="reauth_method_known"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=new_id)
    admin_id: Mapped[UUID] = _admin_id()
    created_at: Mapped[datetime] = _timestamp()
    last_seen_at: Mapped[datetime] = _timestamp()
    absolute_expires_at: Mapped[datetime] = _timestamp()
    revoked_at: Mapped[datetime | None] = _timestamp(nullable=True)
    revoked_reason: Mapped[str | None] = mapped_column(String(30))
    reauth_until: Mapped[datetime | None] = _timestamp(nullable=True)
    reauth_method: Mapped[str | None] = mapped_column(String(10))
    user_agent: Mapped[str | None] = mapped_column(String(200))
    ip_prefix: Mapped[str] = mapped_column(String(50))


class AdminSessionToken(Base):
    __tablename__ = "admin_session_tokens"
    __table_args__ = (
        CheckConstraint("kind IN ('access', 'refresh')", name="kind_known"),
        CheckConstraint("octet_length(token_hash) = 32", name="token_hash_length"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=new_id)
    session_id: Mapped[UUID] = mapped_column(
        ForeignKey("admin_sessions.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(7))
    token_hash: Mapped[bytes] = mapped_column(LargeBinary, unique=True)
    # The refresh token whose rotation produced this one (null for a login's first pair).
    parent_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("admin_session_tokens.id", ondelete="CASCADE"), index=True
    )
    expires_at: Mapped[datetime] = _timestamp()
    created_at: Mapped[datetime] = _timestamp()
    rotated_at: Mapped[datetime | None] = _timestamp(nullable=True)


class AdminMfaChallenge(Base):
    """The password was right; the second factor is still missing."""

    __tablename__ = "admin_mfa_challenges"
    __table_args__ = (
        CheckConstraint("attempts >= 0", name="attempts_not_negative"),
        CheckConstraint("octet_length(token_hash) = 32", name="token_hash_length"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=new_id)
    admin_id: Mapped[UUID] = _admin_id()
    token_hash: Mapped[bytes] = mapped_column(LargeBinary, unique=True)
    created_at: Mapped[datetime] = _timestamp()
    expires_at: Mapped[datetime] = _timestamp()
    attempts: Mapped[int] = mapped_column(Integer, default=0, server_default="0")
    used_at: Mapped[datetime | None] = _timestamp(nullable=True)
    # During enrolment: the new secret, encrypted, until a first code confirms it.
    pending_secret: Mapped[bytes | None] = mapped_column(LargeBinary)


class AdminRecoveryCode(Base):
    """A row per unused code; using a code deletes its row."""

    __tablename__ = "admin_recovery_codes"
    __table_args__ = (CheckConstraint("octet_length(code_hash) = 32", name="code_hash_length"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=new_id)
    admin_id: Mapped[UUID] = _admin_id()
    code_hash: Mapped[bytes] = mapped_column(LargeBinary, unique=True)
    created_at: Mapped[datetime] = _timestamp()
