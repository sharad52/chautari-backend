"""Visitors: an index for the admin list.

Revision ID: 0019
Revises: 0018
Create Date: 2026-12-26
"""

from collections.abc import Sequence

from alembic import op

revision: str = "0019"
down_revision: str | Sequence[str] | None = "0018"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_index("ix_visitors_created_at", "visitors", ["created_at", "id"])


def downgrade() -> None:
    op.drop_index("ix_visitors_created_at", table_name="visitors")
