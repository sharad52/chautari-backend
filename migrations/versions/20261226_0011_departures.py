"""Departures.

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

revision: str = "0011"
down_revision: str | Sequence[str] | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "departures",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("package_id", sa.Uuid(), nullable=False),
        sa.Column("start_date", sa.Date(), nullable=False),
        sa.Column("seats_total", sa.Integer(), nullable=False),
        sa.Column("seats_held", sa.Integer(), nullable=False),
        sa.Column("seats_booked", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=10), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_departures")),
        sa.UniqueConstraint(
            "package_id", "start_date", name=op.f("uq_departures_package_id_start_date")
        ),
        sa.ForeignKeyConstraint(
            ["package_id"],
            ["packages.id"],
            name=op.f("fk_departures_package_id_packages"),
            ondelete="CASCADE",
        ),
        sa.CheckConstraint(
            "status IN ('open', 'closed', 'cancelled')", name=op.f("ck_departures_status_known")
        ),
        sa.CheckConstraint("version >= 1", name=op.f("ck_departures_version_positive")),
        sa.CheckConstraint(
            "seats_total BETWEEN 1 AND 30", name=op.f("ck_departures_seats_in_range")
        ),
        sa.CheckConstraint(
            "seats_booked >= 0 AND seats_held >= 0 AND seats_booked + seats_held <= seats_total",
            name=op.f("ck_departures_seats_not_oversold"),
        ),
    )


def downgrade() -> None:
    op.drop_table("departures")
