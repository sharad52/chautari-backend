"""Pages, FAQs and testimonials.

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0012"
down_revision: str | Sequence[str] | None = "0011"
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
        "pages",
        *_content("pages"),
        sa.Column("slug", sa.String(length=80), nullable=False),
        sa.Column("title", sa.String(length=120), nullable=False),
        sa.Column("summary", sa.String(length=300), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("seo", postgresql.JSONB(), nullable=False),
        sa.UniqueConstraint("slug", name=op.f("uq_pages_slug")),
    )
    op.create_table(
        "faqs",
        *_content("faqs"),
        sa.Column("question", sa.String(length=200), nullable=False),
        sa.Column("answer", sa.Text(), nullable=False),
        sa.Column("scope_type", sa.String(length=20), nullable=False),
        sa.Column("destination_id", sa.Uuid(), nullable=True),
        sa.Column("package_id", sa.Uuid(), nullable=True),
        sa.Column("category", sa.String(length=20), nullable=False),
        sa.Column("position", sa.Integer(), nullable=False),
        sa.ForeignKeyConstraint(
            ["destination_id"],
            ["destinations.id"],
            name=op.f("fk_faqs_destination_id_destinations"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["package_id"],
            ["packages.id"],
            name=op.f("fk_faqs_package_id_packages"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint(
            "CASE scope_type"
            " WHEN 'general' THEN destination_id IS NULL AND package_id IS NULL"
            " WHEN 'destination' THEN destination_id IS NOT NULL AND package_id IS NULL"
            " WHEN 'package' THEN destination_id IS NULL AND package_id IS NOT NULL"
            " ELSE false END",
            name=op.f("ck_faqs_scope_has_its_place"),
        ),
        sa.CheckConstraint(
            "category IN ('booking', 'payment', 'trekking', 'safety', 'other')",
            name=op.f("ck_faqs_category_known"),
        ),
        sa.CheckConstraint("position BETWEEN 0 AND 999", name=op.f("ck_faqs_position_in_range")),
    )
    op.create_table(
        "testimonials",
        *_content("testimonials"),
        sa.Column("author_name", sa.String(length=60), nullable=False),
        sa.Column("author_country", sa.String(length=2), nullable=False),
        sa.Column("quote", sa.Text(), nullable=False),
        sa.Column("rating", sa.Integer(), nullable=True),
        sa.Column("trip_month", sa.String(length=7), nullable=False),
        sa.Column("destination_id", sa.Uuid(), nullable=True),
        sa.Column("package_id", sa.Uuid(), nullable=True),
        sa.Column("photo", postgresql.JSONB(none_as_null=True), nullable=True),
        sa.Column("consent", postgresql.JSONB(none_as_null=True), nullable=True),
        sa.ForeignKeyConstraint(
            ["destination_id"],
            ["destinations.id"],
            name=op.f("fk_testimonials_destination_id_destinations"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["package_id"],
            ["packages.id"],
            name=op.f("fk_testimonials_package_id_packages"),
            ondelete="RESTRICT",
        ),
        sa.CheckConstraint("rating BETWEEN 1 AND 5", name=op.f("ck_testimonials_rating_in_range")),
        sa.CheckConstraint(
            "trip_month ~ '^[0-9]{4}-(0[1-9]|1[0-2])$'",
            name=op.f("ck_testimonials_trip_month_valid"),
        ),
        sa.CheckConstraint(
            "status <> 'published' OR consent IS NOT NULL",
            name=op.f("ck_testimonials_consent_given"),
        ),
    )
    op.create_index(op.f("ix_faqs_destination_id"), "faqs", ["destination_id"])
    op.create_index(op.f("ix_faqs_package_id"), "faqs", ["package_id"])
    op.create_index(op.f("ix_testimonials_destination_id"), "testimonials", ["destination_id"])
    op.create_index(op.f("ix_testimonials_package_id"), "testimonials", ["package_id"])


def downgrade() -> None:
    op.drop_table("testimonials")
    op.drop_table("faqs")
    op.drop_table("pages")
