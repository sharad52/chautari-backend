"""Payments: when the provider was last asked about one.

Revision ID: 0016
Revises: 0015
Create Date: 2026-12-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0016"
down_revision: str | Sequence[str] | None = "0015"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

UNSETTLED = (
    "provider_reference IS NOT NULL AND (status IN ('initiated', 'pending')"
    " OR (status = 'cancelled' AND failure_code IS NOT NULL))"
)


def upgrade() -> None:
    op.add_column("payments", sa.Column("asked_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index(
        "ix_payments_unsettled",
        "payments",
        ["created_at"],
        postgresql_where=sa.text(UNSETTLED),
    )


def downgrade() -> None:
    op.drop_index("ix_payments_unsettled", table_name="payments")
    op.drop_column("payments", "asked_at")
