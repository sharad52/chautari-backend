"""Visitor accounts and their sessions (SS-01, SS-11, DS-02).

Visitor sessions have their own tables: admin sessions will never share them.
Tokens are stored only as SHA-256 hashes.
"""

from datetime import datetime
from uuid import UUID

from sqlalchemy import (
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    LargeBinary,
    String,
    Text,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.core.db import Base
from app.core.ids import new_id

SESSION_KINDS = ("access", "refresh")
ACTION_PURPOSES = ("verify_email", "reset_password")


def _timestamp(*, nullable: bool = False, default_now: bool = False) -> Mapped[datetime]:
    return mapped_column(
        DateTime(timezone=True),
        nullable=nullable,
        server_default=func.now() if default_now else None,
    )


class Visitor(Base):
    __tablename__ = "visitors"
    __table_args__ = (
        CheckConstraint("email = lower(email)", name="email_lowercase"),
        CheckConstraint("status IN ('active', 'disabled')", name="status_known"),
        CheckConstraint(
            "deleted_at IS NOT NULL OR (phone IS NOT NULL AND password_hash IS NOT NULL)",
            name="details_unless_deleted",
        ),
        Index("ix_visitors_created_at", "created_at", "id"),  # the admin list
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=new_id)
    email: Mapped[str] = mapped_column(String(254), unique=True)
    full_name: Mapped[str] = mapped_column(String(80))
    phone: Mapped[str | None] = mapped_column(String(16))
    country: Mapped[str] = mapped_column(String(2))
    password_hash: Mapped[str | None] = mapped_column(Text)
    status: Mapped[str] = mapped_column(String(10), server_default="active")
    email_verified_at: Mapped[datetime | None] = _timestamp(nullable=True)
    terms_accepted_at: Mapped[datetime] = _timestamp(default_now=True)
    terms_version: Mapped[str] = mapped_column(String(20))
    created_at: Mapped[datetime] = _timestamp(default_now=True)
    updated_at: Mapped[datetime] = _timestamp(default_now=True)
    last_login_at: Mapped[datetime | None] = _timestamp(nullable=True)
    deleted_at: Mapped[datetime | None] = _timestamp(nullable=True)


class VisitorSession(Base):
    """One login: the family of tokens that refresh rotation produces."""

    __tablename__ = "visitor_sessions"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=new_id)
    visitor_id: Mapped[UUID] = mapped_column(
        ForeignKey("visitors.id", ondelete="RESTRICT"), index=True
    )
    created_at: Mapped[datetime] = _timestamp()
    last_seen_at: Mapped[datetime] = _timestamp()
    absolute_expires_at: Mapped[datetime] = _timestamp()
    revoked_at: Mapped[datetime | None] = _timestamp(nullable=True)
    revoked_reason: Mapped[str | None] = mapped_column(String(30))
    user_agent: Mapped[str | None] = mapped_column(String(200))
    ip_prefix: Mapped[str] = mapped_column(String(50))


class VisitorSessionToken(Base):
    __tablename__ = "visitor_session_tokens"
    __table_args__ = (
        CheckConstraint("kind IN ('access', 'refresh')", name="kind_known"),
        CheckConstraint("octet_length(token_hash) = 32", name="token_hash_length"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=new_id)
    session_id: Mapped[UUID] = mapped_column(
        ForeignKey("visitor_sessions.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str] = mapped_column(String(7))
    token_hash: Mapped[bytes] = mapped_column(LargeBinary, unique=True)
    # The refresh token whose rotation produced this one (null for a login's first pair).
    parent_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("visitor_session_tokens.id", ondelete="CASCADE"), index=True
    )
    expires_at: Mapped[datetime] = _timestamp()
    created_at: Mapped[datetime] = _timestamp()
    rotated_at: Mapped[datetime | None] = _timestamp(nullable=True)


class VisitorActionToken(Base):
    """Single-use email verification and password reset tokens."""

    __tablename__ = "visitor_action_tokens"
    __table_args__ = (
        CheckConstraint("purpose IN ('verify_email', 'reset_password')", name="purpose_known"),
        CheckConstraint("octet_length(token_hash) = 32", name="token_hash_length"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=new_id)
    visitor_id: Mapped[UUID] = mapped_column(
        ForeignKey("visitors.id", ondelete="CASCADE"), index=True
    )
    purpose: Mapped[str] = mapped_column(String(20))
    token_hash: Mapped[bytes] = mapped_column(LargeBinary, unique=True)
    expires_at: Mapped[datetime] = _timestamp()
    created_at: Mapped[datetime] = _timestamp()
    used_at: Mapped[datetime | None] = _timestamp(nullable=True)
    superseded_at: Mapped[datetime | None] = _timestamp(nullable=True)
