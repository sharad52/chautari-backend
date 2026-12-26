"""Quotes, bookings and idempotency keys.

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-26
"""

from collections.abc import Sequence
from datetime import datetime

import sqlalchemy as sa
from alembic import op

revision: str = "0013"
down_revision: str | Sequence[str] | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def _when(name: str, *, nullable: bool = False) -> sa.Column[datetime]:
    return sa.Column(name, sa.DateTime(timezone=True), nullable=nullable)


def _reference(table: str, column: str, target: str, ondelete: str) -> sa.ForeignKeyConstraint:
    name = op.f(f"fk_{table}_{column}_{target}")
    return sa.ForeignKeyConstraint([column], [f"{target}.id"], name=name, ondelete=ondelete)


def _price(table: str) -> list[sa.schema.SchemaItem]:
    """The columns and rules of a price for a number of people."""
    return [
        sa.Column("people", sa.Integer(), nullable=False),
        sa.Column("price_amount", sa.Integer(), nullable=False),
        sa.Column("price_currency", sa.String(length=3), nullable=False),
        sa.Column("total_amount", sa.BigInteger(), nullable=False),
        sa.CheckConstraint("people BETWEEN 1 AND 30", name=op.f(f"ck_{table}_people_in_range")),
        sa.CheckConstraint(
            "price_currency IN ('NPR', 'USD')", name=op.f(f"ck_{table}_currency_known")
        ),
        sa.CheckConstraint(
            "price_amount > 0 AND total_amount = price_amount::bigint * people",
            name=op.f(f"ck_{table}_total_is_the_sum"),
        ),
    ]


def upgrade() -> None:
    op.create_table(
        "quotes",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("visitor_id", sa.Uuid(), nullable=False),
        sa.Column("package_id", sa.Uuid(), nullable=False),
        sa.Column("departure_id", sa.Uuid(), nullable=False),
        *_price("quotes"),
        _when("created_at"),
        _when("expires_at"),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_quotes")),
        _reference("quotes", "visitor_id", "visitors", "CASCADE"),
        _reference("quotes", "package_id", "packages", "CASCADE"),
        _reference("quotes", "departure_id", "departures", "CASCADE"),
    )
    for column in ("visitor_id", "package_id", "departure_id"):
        op.create_index(op.f(f"ix_quotes_{column}"), "quotes", [column])

    op.create_table(
        "bookings",
        sa.Column("id", sa.Uuid(), nullable=False),
        sa.Column("booking_number", sa.String(length=10), nullable=False),
        sa.Column("visitor_id", sa.Uuid(), nullable=False),
        sa.Column("quote_id", sa.Uuid(), nullable=False),
        sa.Column("package_id", sa.Uuid(), nullable=False),
        sa.Column("departure_id", sa.Uuid(), nullable=False),
        sa.Column("package_slug", sa.String(length=80), nullable=False),
        sa.Column("package_title", sa.String(length=120), nullable=False),
        sa.Column("departure_date", sa.Date(), nullable=False),
        *_price("bookings"),
        sa.Column("paid_amount", sa.BigInteger(), nullable=False),
        sa.Column("status", sa.String(length=30), nullable=False),
        _when("hold_expires_at", nullable=True),
        sa.Column("lead_name", sa.String(length=80), nullable=False),
        sa.Column("lead_email", sa.String(length=254), nullable=False),
        sa.Column("lead_phone", sa.String(length=16), nullable=False),
        sa.Column("lead_country", sa.String(length=2), nullable=False),
        sa.Column("note", sa.Text(), nullable=True),
        sa.Column("cancel_reason", sa.Text(), nullable=True),
        _when("cancel_requested_at", nullable=True),
        _when("created_at"),
        _when("updated_at"),
        sa.Column("version", sa.Integer(), nullable=False),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_bookings")),
        sa.UniqueConstraint("booking_number", name=op.f("uq_bookings_booking_number")),
        sa.UniqueConstraint("quote_id", name=op.f("uq_bookings_quote_id")),
        _reference("bookings", "visitor_id", "visitors", "RESTRICT"),
        _reference("bookings", "quote_id", "quotes", "RESTRICT"),
        _reference("bookings", "package_id", "packages", "RESTRICT"),
        _reference("bookings", "departure_id", "departures", "RESTRICT"),
        sa.CheckConstraint(
            "booking_number ~ '^HST-[A-HJ-NP-Z2-9]{6}$'",
            name=op.f("ck_bookings_booking_number_well_formed"),
        ),
        sa.CheckConstraint(
            "status IN ('pending_payment', 'pending_confirmation', 'confirmed',"
            " 'cancellation_requested', 'cancelled', 'declined', 'expired')",
            name=op.f("ck_bookings_status_known"),
        ),
        sa.CheckConstraint(
            "(status = 'pending_payment') = (hold_expires_at IS NOT NULL)",
            name=op.f("ck_bookings_held_while_unpaid"),
        ),
        sa.CheckConstraint(
            "paid_amount IN (0, total_amount)", name=op.f("ck_bookings_paid_in_full_or_not")
        ),
        sa.CheckConstraint(
            "status NOT IN ('pending_confirmation', 'confirmed', 'cancellation_requested')"
            " OR paid_amount > 0",
            name=op.f("ck_bookings_paid_before_confirmation"),
        ),
        sa.CheckConstraint(
            "(cancel_reason IS NULL) = (cancel_requested_at IS NULL)",
            name=op.f("ck_bookings_cancellation_reason_with_time"),
        ),
        sa.CheckConstraint(
            "status <> 'cancellation_requested' OR cancel_requested_at IS NOT NULL",
            name=op.f("ck_bookings_cancellation_was_requested"),
        ),
        sa.CheckConstraint("version >= 1", name=op.f("ck_bookings_version_positive")),
    )
    op.create_index(
        "ix_bookings_held",
        "bookings",
        ["hold_expires_at"],
        postgresql_where=sa.text("status = 'pending_payment'"),
    )
    op.create_index("ix_bookings_visitor_id_created_at", "bookings", ["visitor_id", "created_at"])
    op.create_index(op.f("ix_bookings_package_id"), "bookings", ["package_id"])
    op.create_index(op.f("ix_bookings_departure_id"), "bookings", ["departure_id"])

    op.create_table(
        "idempotency_keys",
        sa.Column("visitor_id", sa.Uuid(), nullable=False),
        sa.Column("operation", sa.String(length=20), nullable=False),
        sa.Column("key", sa.Uuid(), nullable=False),
        sa.Column("body_hash", sa.String(length=64), nullable=False),
        sa.Column("result_id", sa.Uuid(), nullable=False),
        _when("created_at"),
        sa.PrimaryKeyConstraint("visitor_id", "operation", "key", name=op.f("pk_idempotency_keys")),
        _reference("idempotency_keys", "visitor_id", "visitors", "CASCADE"),
    )


def downgrade() -> None:
    op.drop_table("idempotency_keys")
    op.drop_table("bookings")
    op.drop_table("quotes")
