"""Visitors, their sessions, session tokens and action tokens.

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-22
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

NOW = sa.text("now()")


def _ts(name: str, *, nullable: bool = False, default_now: bool = False) -> sa.Column[object]:
    return sa.Column(
        name,
        sa.DateTime(timezone=True),
        nullable=nullable,
        server_default=NOW if default_now else None,
    )


def upgrade() -> None:
    op.create_table(
        "visitors",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("email", sa.String(length=254), nullable=False),
        sa.Column("full_name", sa.String(length=80), nullable=False),
        sa.Column("phone", sa.String(length=16), nullable=True),
        sa.Column("country", sa.String(length=2), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=True),
        sa.Column("status", sa.String(length=10), server_default="active", nullable=False),
        _ts("email_verified_at", nullable=True),
        _ts("terms_accepted_at", default_now=True),
        sa.Column("terms_version", sa.String(length=20), nullable=False),
        _ts("created_at", default_now=True),
        _ts("updated_at", default_now=True),
        _ts("last_login_at", nullable=True),
        _ts("deleted_at", nullable=True),
        sa.CheckConstraint("email = lower(email)", name=op.f("ck_visitors_email_lowercase")),
        sa.CheckConstraint(
            "status IN ('active', 'disabled')", name=op.f("ck_visitors_status_known")
        ),
        sa.CheckConstraint(
            "deleted_at IS NOT NULL OR (phone IS NOT NULL AND password_hash IS NOT NULL)",
            name=op.f("ck_visitors_details_unless_deleted"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_visitors")),
        sa.UniqueConstraint("email", name=op.f("uq_visitors_email")),
    )
    op.create_table(
        "visitor_sessions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("visitor_id", sa.Uuid(), nullable=False),
        _ts("created_at"),
        _ts("last_seen_at"),
        _ts("absolute_expires_at"),
        _ts("revoked_at", nullable=True),
        sa.Column("revoked_reason", sa.String(length=30), nullable=True),
        sa.Column("user_agent", sa.String(length=200), nullable=True),
        sa.Column("ip_prefix", sa.String(length=50), nullable=False),
        sa.ForeignKeyConstraint(
            ["visitor_id"],
            ["visitors.id"],
            name=op.f("fk_visitor_sessions_visitor_id_visitors"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_visitor_sessions")),
    )
    op.create_index(
        op.f("ix_visitor_sessions_visitor_id"), "visitor_sessions", ["visitor_id"], unique=False
    )
    op.create_table(
        "visitor_session_tokens",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=7), nullable=False),
        sa.Column("token_hash", sa.LargeBinary(), nullable=False),
        sa.Column("parent_id", sa.Uuid(), nullable=True),
        _ts("expires_at"),
        _ts("created_at"),
        _ts("rotated_at", nullable=True),
        sa.CheckConstraint(
            "kind IN ('access', 'refresh')", name=op.f("ck_visitor_session_tokens_kind_known")
        ),
        sa.CheckConstraint(
            "octet_length(token_hash) = 32",
            name=op.f("ck_visitor_session_tokens_token_hash_length"),
        ),
        sa.ForeignKeyConstraint(
            ["parent_id"],
            ["visitor_session_tokens.id"],
            name=op.f("fk_visitor_session_tokens_parent_id_visitor_session_tokens"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["visitor_sessions.id"],
            name=op.f("fk_visitor_session_tokens_session_id_visitor_sessions"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_visitor_session_tokens")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_visitor_session_tokens_token_hash")),
    )
    op.create_index(
        op.f("ix_visitor_session_tokens_parent_id"),
        "visitor_session_tokens",
        ["parent_id"],
        unique=False,
    )
    op.create_index(
        op.f("ix_visitor_session_tokens_session_id"),
        "visitor_session_tokens",
        ["session_id"],
        unique=False,
    )
    op.create_table(
        "visitor_action_tokens",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("visitor_id", sa.Uuid(), nullable=False),
        sa.Column("purpose", sa.String(length=20), nullable=False),
        sa.Column("token_hash", sa.LargeBinary(), nullable=False),
        _ts("expires_at"),
        _ts("created_at"),
        _ts("used_at", nullable=True),
        _ts("superseded_at", nullable=True),
        sa.CheckConstraint(
            "purpose IN ('verify_email', 'reset_password')",
            name=op.f("ck_visitor_action_tokens_purpose_known"),
        ),
        sa.CheckConstraint(
            "octet_length(token_hash) = 32",
            name=op.f("ck_visitor_action_tokens_token_hash_length"),
        ),
        sa.ForeignKeyConstraint(
            ["visitor_id"],
            ["visitors.id"],
            name=op.f("fk_visitor_action_tokens_visitor_id_visitors"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_visitor_action_tokens")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_visitor_action_tokens_token_hash")),
    )
    op.create_index(
        op.f("ix_visitor_action_tokens_visitor_id"),
        "visitor_action_tokens",
        ["visitor_id"],
        unique=False,
    )


def downgrade() -> None:
    op.drop_index(op.f("ix_visitor_action_tokens_visitor_id"), table_name="visitor_action_tokens")
    op.drop_table("visitor_action_tokens")
    op.drop_index(op.f("ix_visitor_session_tokens_session_id"), table_name="visitor_session_tokens")
    op.drop_index(op.f("ix_visitor_session_tokens_parent_id"), table_name="visitor_session_tokens")
    op.drop_table("visitor_session_tokens")
    op.drop_index(op.f("ix_visitor_sessions_visitor_id"), table_name="visitor_sessions")
    op.drop_table("visitor_sessions")
    op.drop_table("visitors")
