"""Guides and packages.

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0010"
down_revision: str | Sequence[str] | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _content(table: str) -> list[sa.schema.SchemaItem]:
    """The columns and rules every content table has."""
    return [
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("status", sa.String(length=10), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.PrimaryKeyConstraint("id", name=f"pk_{table}"),
        sa.CheckConstraint(
            "status IN ('draft', 'published', 'archived')", name=op.f(f"ck_{table}_status_known")
        ),
        sa.CheckConstraint("version >= 1", name=op.f(f"ck_{table}_version_positive")),
        sa.CheckConstraint(
            "status <> 'published' OR published_at IS NOT NULL",
            name=op.f(f"ck_{table}_published_has_a_date"),
        ),
        *(
            sa.ForeignKeyConstraint(
                [column],
                ["admin_users.id"],
                name=op.f(f"fk_{table}_{column}_admin_users"),
                ondelete="RESTRICT",
            )
            for column in ("created_by", "updated_by")
        ),
    ]


def upgrade() -> None:
    op.create_table(
        "guides",
        *_content("guides"),
        sa.Column("slug", sa.String(length=80), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("photo", postgresql.JSONB(none_as_null=True), nullable=True),
        sa.Column("bio", sa.Text(), nullable=False),
        sa.Column("languages", postgresql.JSONB(), nullable=False),
        sa.Column("years_experience", sa.Integer(), nullable=False),
        sa.Column("availability", sa.String(length=20), nullable=False),
        sa.Column("availability_note", sa.String(length=200), nullable=False),
        sa.Column("licence_number", sa.String(length=40), nullable=True),
        sa.Column("contact", postgresql.JSONB(), nullable=False),
        sa.UniqueConstraint("slug", name=op.f("uq_guides_slug")),
        sa.CheckConstraint(
            "years_experience BETWEEN 0 AND 60", name=op.f("ck_guides_experience_in_range")
        ),
        sa.CheckConstraint(
            "availability IN ('available', 'limited', 'unavailable')",
            name=op.f("ck_guides_availability_known"),
        ),
    )
    op.create_table(
        "packages",
        *_content("packages"),
        sa.Column("slug", sa.String(length=80), nullable=False),
        sa.Column("title", sa.String(length=120), nullable=False),
        sa.Column("destination_id", sa.Uuid(), nullable=False),
        sa.Column("route_id", sa.Uuid(), nullable=False),
        sa.Column("duration_days", sa.Integer(), nullable=False),
        sa.Column("price_amount", sa.Integer(), nullable=False),
        sa.Column("price_currency", sa.String(length=3), nullable=False),
        sa.Column("group_min", sa.Integer(), nullable=False),
        sa.Column("group_max", sa.Integer(), nullable=False),
        sa.Column("included", postgresql.JSONB(), nullable=False),
        sa.Column("not_included", postgresql.JSONB(), nullable=False),
        sa.Column("cancellation_policy", sa.Text(), nullable=False),
        sa.Column("cover_image", postgresql.JSONB(none_as_null=True), nullable=True),
        sa.Column("seo", postgresql.JSONB(), nullable=False),
        sa.UniqueConstraint("slug", name=op.f("uq_packages_slug")),
        sa.ForeignKeyConstraint(
            ["destination_id"],
            ["destinations.id"],
            name=op.f("fk_packages_destination_id_destinations"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["route_id", "destination_id"],
            ["routes.id", "routes.destination_id"],
            name=op.f("fk_packages_route_id_routes"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "duration_days BETWEEN 1 AND 60", name=op.f("ck_packages_duration_in_range")
        ),
        sa.CheckConstraint(
            "price_amount BETWEEN 1 AND 100000000", name=op.f("ck_packages_price_in_range")
        ),
        sa.CheckConstraint(
            "price_currency IN ('NPR', 'USD')", name=op.f("ck_packages_currency_known")
        ),
        sa.CheckConstraint(
            "group_min BETWEEN 1 AND group_max AND group_max <= 30",
            name=op.f("ck_packages_group_in_range"),
        ),
    )
    op.create_index(op.f("ix_packages_destination_id"), "packages", ["destination_id"])
    op.create_index(op.f("ix_packages_route_id"), "packages", ["route_id"])
    op.create_table(
        "guide_destinations",
        sa.Column("guide_id", sa.Uuid(), nullable=False),
        sa.Column("destination_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("guide_id", "destination_id", name=op.f("pk_guide_destinations")),
        sa.ForeignKeyConstraint(
            ["guide_id"],
            ["guides.id"],
            name=op.f("fk_guide_destinations_guide_id_guides"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["destination_id"],
            ["destinations.id"],
            name=op.f("fk_guide_destinations_destination_id_destinations"),
            ondelete="RESTRICT",
        ),
    )
    op.create_index(
        op.f("ix_guide_destinations_destination_id"), "guide_destinations", ["destination_id"]
    )
    op.create_table(
        "package_guides",
        sa.Column("package_id", sa.Uuid(), nullable=False),
        sa.Column("guide_id", sa.Uuid(), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("package_id", "guide_id", name=op.f("pk_package_guides")),
        sa.ForeignKeyConstraint(
            ["package_id"],
            ["packages.id"],
            name=op.f("fk_package_guides_package_id_packages"),
            ondelete="CASCADE",
        ),
        sa.ForeignKeyConstraint(
            ["guide_id"],
            ["guides.id"],
            name=op.f("fk_package_guides_guide_id_guides"),
            ondelete="RESTRICT",
        ),
    )
    op.create_index(op.f("ix_package_guides_guide_id"), "package_guides", ["guide_id"])


def downgrade() -> None:
    op.drop_table("package_guides")
    op.drop_table("guide_destinations")
    op.drop_table("packages")
    op.drop_table("guides")
