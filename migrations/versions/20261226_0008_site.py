"""Site settings, regions and homepage sections.

Revision ID: 0008
Revises: 0007
Create Date: 2026-12-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0008"
down_revision: str | Sequence[str] | None = "0007"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "site_settings",
        sa.Column("id", sa.SmallInteger(), autoincrement=False, nullable=False),
        sa.Column("data", postgresql.JSONB(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.CheckConstraint("id = 1", name=op.f("ck_site_settings_only_one")),
        sa.CheckConstraint("version >= 1", name=op.f("ck_site_settings_version_positive")),
        sa.ForeignKeyConstraint(
            ["updated_by"],
            ["admin_users.id"],
            name=op.f("fk_site_settings_updated_by_admin_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_site_settings")),
    )
    op.create_table(
        "regions",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("slug", sa.String(length=80), nullable=False),
        sa.Column("name", sa.String(length=60), nullable=False),
        sa.Column("summary", sa.String(length=300), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.CheckConstraint("position BETWEEN 0 AND 999", name=op.f("ck_regions_position_in_range")),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_regions")),
        sa.UniqueConstraint(
            "slug", name=op.f("uq_regions_slug"), deferrable=True, initially="DEFERRED"
        ),
    )
    op.create_table(
        "homepage_sections",
        sa.Column("type", sa.String(length=20), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.Column("visible", sa.Boolean(), nullable=False),
        sa.Column("data", postgresql.JSONB(), nullable=False),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.CheckConstraint(
            "type IN ('hero', 'nextDepartures', 'valueProps', 'popularDestinations', 'regions', "
            "'howItWorks', 'guidesCta', 'testimonials', 'faq')",
            name=op.f("ck_homepage_sections_type_known"),
        ),
        sa.CheckConstraint(
            "position BETWEEN 0 AND 20", name=op.f("ck_homepage_sections_position_in_range")
        ),
        sa.CheckConstraint(
            "(type = 'hero') = (position = 0) AND (type <> 'hero' OR visible)",
            name=op.f("ck_homepage_sections_hero_first_and_visible"),
        ),
        sa.CheckConstraint("version >= 1", name=op.f("ck_homepage_sections_version_positive")),
        sa.ForeignKeyConstraint(
            ["updated_by"],
            ["admin_users.id"],
            name=op.f("fk_homepage_sections_updated_by_admin_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("type", name=op.f("pk_homepage_sections")),
        sa.UniqueConstraint(
            "position",
            name=op.f("uq_homepage_sections_position"),
            deferrable=True,
            initially="DEFERRED",
        ),
    )


def downgrade() -> None:
    op.drop_table("homepage_sections")
    op.drop_table("regions")
    op.drop_table("site_settings")
