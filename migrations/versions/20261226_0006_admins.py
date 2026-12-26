"""Superadmins, their sessions, challenges and recovery codes.

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0006"
down_revision: str | Sequence[str] | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "admin_users",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("email", sa.String(length=254), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("password_hash", sa.Text(), nullable=False),
        sa.Column("status", sa.String(length=10), nullable=False, server_default="active"),
        sa.Column("totp_secret", sa.LargeBinary(), nullable=True),
        sa.Column("totp_last_step", sa.BigInteger(), nullable=True),
        sa.Column("mfa_enrolled_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("enrolment_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint("email = lower(email)", name=op.f("ck_admin_users_email_lowercase")),
        sa.CheckConstraint(
            "status IN ('active', 'disabled')", name=op.f("ck_admin_users_status_known")
        ),
        sa.CheckConstraint(
            "(mfa_enrolled_at IS NULL) = (totp_secret IS NULL)",
            name=op.f("ck_admin_users_enrolled_with_secret"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_admin_users")),
        sa.UniqueConstraint("email", name=op.f("uq_admin_users_email")),
    )
    op.create_table(
        "admin_sessions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("admin_id", sa.Uuid(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("absolute_expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_reason", sa.String(length=30), nullable=True),
        sa.Column("reauth_until", sa.DateTime(timezone=True), nullable=True),
        sa.Column("reauth_method", sa.String(length=10), nullable=True),
        sa.Column("user_agent", sa.String(length=200), nullable=True),
        sa.Column("ip_prefix", sa.String(length=50), nullable=False),
        sa.CheckConstraint(
            "reauth_method IN ('password', 'code')",
            name=op.f("ck_admin_sessions_reauth_method_known"),
        ),
        sa.ForeignKeyConstraint(
            ["admin_id"],
            ["admin_users.id"],
            name=op.f("fk_admin_sessions_admin_id_admin_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_admin_sessions")),
    )
    op.create_index(op.f("ix_admin_sessions_admin_id"), "admin_sessions", ["admin_id"])
    op.create_table(
        "admin_session_tokens",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("session_id", sa.Uuid(), nullable=False),
        sa.Column("kind", sa.String(length=7), nullable=False),
        sa.Column("token_hash", sa.LargeBinary(), nullable=False),
        sa.Column("parent_id", sa.Uuid(), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("rotated_at", sa.DateTime(timezone=True), nullable=True),
        sa.CheckConstraint(
            "kind IN ('access', 'refresh')", name=op.f("ck_admin_session_tokens_kind_known")
        ),
        sa.CheckConstraint(
            "octet_length(token_hash) = 32", name=op.f("ck_admin_session_tokens_token_hash_length")
        ),
        sa.ForeignKeyConstraint(
            ["session_id"],
            ["admin_sessions.id"],
            name=op.f("fk_admin_session_tokens_session_id_admin_sessions"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["parent_id"],
            ["admin_session_tokens.id"],
            name=op.f("fk_admin_session_tokens_parent_id_admin_session_tokens"),
            ondelete="CASCADE",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_admin_session_tokens")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_admin_session_tokens_token_hash")),
    )
    op.create_index(
        op.f("ix_admin_session_tokens_session_id"), "admin_session_tokens", ["session_id"]
    )
    op.create_index(
        op.f("ix_admin_session_tokens_parent_id"), "admin_session_tokens", ["parent_id"]
    )
    op.create_table(
        "admin_mfa_challenges",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("admin_id", sa.Uuid(), nullable=False),
        sa.Column("token_hash", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("used_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("pending_secret", sa.LargeBinary(), nullable=True),
        sa.CheckConstraint(
            "attempts >= 0", name=op.f("ck_admin_mfa_challenges_attempts_not_negative")
        ),
        sa.CheckConstraint(
            "octet_length(token_hash) = 32", name=op.f("ck_admin_mfa_challenges_token_hash_length")
        ),
        sa.ForeignKeyConstraint(
            ["admin_id"],
            ["admin_users.id"],
            name=op.f("fk_admin_mfa_challenges_admin_id_admin_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_admin_mfa_challenges")),
        sa.UniqueConstraint("token_hash", name=op.f("uq_admin_mfa_challenges_token_hash")),
    )
    op.create_index(op.f("ix_admin_mfa_challenges_admin_id"), "admin_mfa_challenges", ["admin_id"])
    op.create_table(
        "admin_recovery_codes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("admin_id", sa.Uuid(), nullable=False),
        sa.Column("code_hash", sa.LargeBinary(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint(
            "octet_length(code_hash) = 32", name=op.f("ck_admin_recovery_codes_code_hash_length")
        ),
        sa.ForeignKeyConstraint(
            ["admin_id"],
            ["admin_users.id"],
            name=op.f("fk_admin_recovery_codes_admin_id_admin_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_admin_recovery_codes")),
        sa.UniqueConstraint("code_hash", name=op.f("uq_admin_recovery_codes_code_hash")),
    )
    op.create_index(op.f("ix_admin_recovery_codes_admin_id"), "admin_recovery_codes", ["admin_id"])


def downgrade() -> None:
    for table in (
        "admin_recovery_codes",
        "admin_mfa_challenges",
        "admin_session_tokens",
        "admin_sessions",
        "admin_users",
    ):
        op.drop_table(table)
