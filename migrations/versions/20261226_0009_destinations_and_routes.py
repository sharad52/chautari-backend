"""Destinations, routes and the addresses items had before.

Revision ID: 0009
Revises: 0008
Create Date: 2026-12-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0009"
down_revision: str | Sequence[str] | None = "0008"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

REFERENCE_ROUTE = "fk_destinations_reference_route_id_routes"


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
        "old_slugs",
        sa.Column("entity_type", sa.String(length=20), nullable=False),
        sa.Column("slug", sa.String(length=80), nullable=False),
        sa.Column("entity_id", sa.Uuid(), nullable=False),
        sa.PrimaryKeyConstraint("entity_type", "slug", name=op.f("pk_old_slugs")),
    )
    op.create_index(op.f("ix_old_slugs_entity_id"), "old_slugs", ["entity_id"])
    op.create_table(
        "destinations",
        *_content("destinations"),
        sa.Column("slug", sa.String(length=80), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("region_id", sa.Uuid(), nullable=False),
        sa.Column("summary", sa.String(length=300), nullable=False),
        sa.Column("description", sa.Text(), nullable=False),
        sa.Column("difficulty", sa.String(length=20), nullable=False),
        sa.Column("typical_days_min", sa.Integer(), nullable=False),
        sa.Column("typical_days_max", sa.Integer(), nullable=False),
        sa.Column("max_altitude_m", sa.Integer(), nullable=False),
        sa.Column("best_seasons", postgresql.JSONB(), nullable=False),
        sa.Column("permits", postgresql.JSONB(), nullable=False),
        sa.Column("start_point", sa.String(length=80), nullable=False),
        sa.Column("end_point", sa.String(length=80), nullable=False),
        sa.Column("reference_route_id", sa.Uuid(), nullable=True),
        sa.Column("cover_image", postgresql.JSONB(none_as_null=True), nullable=True),
        sa.Column("gallery", postgresql.JSONB(), nullable=False),
        sa.Column("popularity", sa.Integer(), nullable=False),
        sa.Column("seo", postgresql.JSONB(), nullable=False),
        sa.UniqueConstraint("slug", name=op.f("uq_destinations_slug")),
        sa.ForeignKeyConstraint(
            ["region_id"],
            ["regions.id"],
            name=op.f("fk_destinations_region_id_regions"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "typical_days_min BETWEEN 1 AND typical_days_max AND typical_days_max <= 60",
            name=op.f("ck_destinations_typical_days_in_range"),
        ),
        sa.CheckConstraint(
            "max_altitude_m BETWEEN 0 AND 8849", name=op.f("ck_destinations_altitude_in_range")
        ),
        sa.CheckConstraint(
            "popularity BETWEEN 0 AND 1000", name=op.f("ck_destinations_popularity_in_range")
        ),
        sa.CheckConstraint(
            "difficulty IN ('easy', 'moderate', 'challenging', 'strenuous')",
            name=op.f("ck_destinations_difficulty_known"),
        ),
    )
    op.create_index(op.f("ix_destinations_region_id"), "destinations", ["region_id"])
    op.create_index(
        op.f("ix_destinations_reference_route_id"), "destinations", ["reference_route_id"]
    )
    op.create_table(
        "routes",
        *_content("routes"),
        sa.Column("slug", sa.String(length=80), nullable=False),
        sa.Column("name", sa.String(length=80), nullable=False),
        sa.Column("destination_id", sa.Uuid(), nullable=False),
        sa.Column("summary", sa.String(length=300), nullable=False),
        sa.Column("distance_km", sa.Double(), nullable=True),
        sa.Column("days", postgresql.JSONB(), nullable=False),
        sa.UniqueConstraint("slug", name=op.f("uq_routes_slug")),
        sa.UniqueConstraint("id", "destination_id", name=op.f("uq_routes_id_destination_id")),
        sa.ForeignKeyConstraint(
            ["destination_id"],
            ["destinations.id"],
            name=op.f("fk_routes_destination_id_destinations"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "jsonb_array_length(days) BETWEEN 1 AND 60", name=op.f("ck_routes_days_in_range")
        ),
        sa.CheckConstraint(
            "distance_km BETWEEN 0 AND 500", name=op.f("ck_routes_distance_in_range")
        ),
    )
    op.create_index(op.f("ix_routes_destination_id"), "routes", ["destination_id"])
    op.create_foreign_key(
        REFERENCE_ROUTE,
        "destinations",
        "routes",
        ["reference_route_id", "id"],
        ["id", "destination_id"],
        ondelete="RESTRICT",
    )


def downgrade() -> None:
    op.drop_constraint(REFERENCE_ROUTE, "destinations", type_="foreignkey")
    op.drop_table("routes")
    op.drop_table("destinations")
    op.drop_table("old_slugs")
