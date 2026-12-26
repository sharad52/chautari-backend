"""Superadmins: the authenticator that waits to be confirmed.

Revision ID: 0020
Revises: 0019
Create Date: 2026-12-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0020"
down_revision: str | Sequence[str] | None = "0019"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.add_column("admin_users", sa.Column("new_totp_secret", sa.LargeBinary(), nullable=True))
    op.add_column(
        "admin_users", sa.Column("new_totp_expires_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_check_constraint(
        op.f("ck_admin_users_new_secret_expires"),
        "admin_users",
        "(new_totp_secret IS NULL) = (new_totp_expires_at IS NULL)",
    )


def downgrade() -> None:
    op.drop_constraint(op.f("ck_admin_users_new_secret_expires"), "admin_users", type_="check")
    op.drop_column("admin_users", "new_totp_expires_at")
    op.drop_column("admin_users", "new_totp_secret")
