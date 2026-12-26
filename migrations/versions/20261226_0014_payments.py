"""Payments.

Revision ID: 0014
Revises: 0013
Create Date: 2026-12-26
"""

from collections.abc import Sequence
from datetime import datetime

import sqlalchemy as sa
from alembic import op

revision: str = "0014"
down_revision: str | Sequence[str] | None = "0013"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _when(name: str, *, nullable: bool = False) -> sa.Column[datetime]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def upgrade() -> None:
    op.create_table(
        "payments",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("booking_id", sa.Uuid(), nullable=False),
        sa.Column("provider", sa.String(length=30), nullable=False),
        sa.Column("provider_reference", sa.String(length=100), nullable=True),
        sa.Column("status", sa.String(length=20), nullable=False),
        sa.Column("amount", sa.BigInteger(), nullable=False),
        sa.Column("currency", sa.String(length=3), nullable=False),
        sa.Column("checkout_url", sa.Text(), nullable=True),
        sa.Column("failure_code", sa.String(length=50), nullable=True),
        _when("expires_at"),
        _when("verified_at", nullable=True),
        _when("created_at"),
        _when("updated_at"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_payments")),
        sa.ForeignKeyConstraint(
            ["booking_id"],
            ["bookings.id"],
            name=op.f("fk_payments_booking_id_bookings"),
            ondelete="RESTRICT",
        ),
        sa.UniqueConstraint(
            "provider", "provider_reference", name=op.f("uq_payments_provider_provider_reference")
        ),
        sa.CheckConstraint(
            "status IN ('initiated', 'pending', 'succeeded', 'failed', 'cancelled', 'refunded')",
            name=op.f("ck_payments_status_known"),
        ),
        sa.CheckConstraint("amount > 0", name=op.f("ck_payments_amount_positive")),
        sa.CheckConstraint("currency IN ('NPR', 'USD')", name=op.f("ck_payments_currency_known")),
        sa.CheckConstraint(
            "status NOT IN ('succeeded', 'refunded') OR verified_at IS NOT NULL",
            name=op.f("ck_payments_paid_is_verified"),
        ),
    )
    op.create_index("ix_payments_booking_id_created_at", "payments", ["booking_id", "created_at"])
    op.create_index(
        "uq_payments_one_open",
        "payments",
        ["booking_id"],
        unique=True,
        postgresql_where=sa.text("status IN ('initiated', 'pending')"),
    )


def downgrade() -> None:
    op.drop_table("payments")
