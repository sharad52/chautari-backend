"""The media library and where its images are used.

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-26
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision: str = "0007"
down_revision: str | Sequence[str] | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    op.create_table(
        "media",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("storage_key", sa.String(length=100), nullable=False),
        sa.Column("upload_sha256", sa.String(length=64), nullable=False),
        sa.Column("filename", sa.String(length=120), nullable=False),
        sa.Column("mime_type", sa.String(length=20), nullable=False),
        sa.Column("bytes", sa.Integer(), nullable=False),
        sa.Column("width", sa.Integer(), nullable=False),
        sa.Column("height", sa.Integer(), nullable=False),
        sa.Column("blur_data_url", sa.Text(), nullable=True),
        sa.Column("default_alt", sa.String(length=200), nullable=False),
        sa.Column("credit", postgresql.JSONB(none_as_null=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=True),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.CheckConstraint(
            "mime_type IN ('image/jpeg', 'image/png', 'image/webp', 'image/avif')",
            name=op.f("ck_media_mime_type_known"),
        ),
        sa.CheckConstraint("bytes BETWEEN 1 AND 10485760", name=op.f("ck_media_bytes_in_range")),
        sa.CheckConstraint(
            "width BETWEEN 1 AND 8000 AND height BETWEEN 1 AND 8000",
            name=op.f("ck_media_size_in_range"),
        ),
        sa.CheckConstraint("version >= 1", name=op.f("ck_media_version_positive")),
        sa.ForeignKeyConstraint(
            ["created_by"],
            ["admin_users.id"],
            name=op.f("fk_media_created_by_admin_users"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_media")),
        sa.UniqueConstraint("storage_key", name=op.f("uq_media_storage_key")),
        sa.UniqueConstraint("upload_sha256", name=op.f("uq_media_upload_sha256")),
    )
    op.create_index("ix_media_created_at", "media", ["created_at"])
    op.create_table(
        "media_uses",
        sa.Column("media_id", sa.Uuid(), nullable=False),
        sa.Column("entity_type", sa.String(length=40), nullable=False),
        sa.Column("entity_id", sa.String(length=64), nullable=False),
        sa.Column("title", sa.String(length=120), nullable=False),
        sa.ForeignKeyConstraint(
            ["media_id"],
            ["media.id"],
            name=op.f("fk_media_uses_media_id_media"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("media_id", "entity_type", "entity_id", name=op.f("pk_media_uses")),
    )
    op.create_index("ix_media_uses_entity", "media_uses", ["entity_type", "entity_id"])


def downgrade() -> None:
    op.drop_table("media_uses")
    op.drop_table("media")
