"""Bookings: indexes for the admin list, and the reason the owner gives for a decision.

Revision ID: 0017
Revises: 0016
Create Date: 2026-12-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0017"
down_revision: str | Sequence[str] | None = "0016"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("bookings", sa.Column("decision_reason", sa.String(500), nullable=True))
    op.create_index("ix_bookings_created_at", "bookings", ["created_at", "id"])
    op.create_index("ix_bookings_departure_date", "bookings", ["departure_date", "created_at"])
    op.create_index("ix_bookings_status_created_at", "bookings", ["status", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_bookings_status_created_at", table_name="bookings")
    op.drop_index("ix_bookings_departure_date", table_name="bookings")
    op.drop_index("ix_bookings_created_at", table_name="bookings")
    op.drop_column("bookings", "decision_reason")
