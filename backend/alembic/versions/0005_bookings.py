"""bookings

Revision ID: 0005
Revises: 0004
Create Date: 2026-12-12 00:51:05.035661

One row per player's spot, with the two partial unique indexes that back up the venue row lock
(ADR-008). Deliberately no EXCLUDE constraint on bookings; btree_gist stays for admin_blocks.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0005"
down_revision: str | Sequence[str] | None = "0004"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create bookings, its partial unique indexes and its query indexes."""
    op.create_table(
        "bookings",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("user_id", sa.Uuid(), nullable=False),
        sa.Column("venue_id", sa.Integer(), nullable=False),
        sa.Column("sport_id", sa.Integer(), nullable=False),
        sa.Column("booking_date", sa.Date(), nullable=False),
        sa.Column("start_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("spot_no", sa.SmallInteger(), nullable=False),
        sa.Column(
            "status",
            sa.String(length=20),
            server_default=sa.text("'CONFIRMED'"),
            nullable=False,
        ),
        sa.Column("cancellation_reason", sa.Text(), nullable=True),
        sa.Column("no_show_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("no_show_by", sa.Uuid(), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("spot_no >= 1", name=op.f("ck_bookings_spot_no_min")),
        sa.CheckConstraint(
            "status IN ('CONFIRMED', 'CANCELLED_BY_USER', 'CANCELLED_BY_ADMIN', 'NO_SHOW')",
            name=op.f("ck_bookings_status"),
        ),
        sa.CheckConstraint(
            "(status = 'NO_SHOW') = (no_show_at IS NOT NULL)",
            name=op.f("ck_bookings_no_show_at"),
        ),
        sa.CheckConstraint("start_time < end_time", name=op.f("ck_bookings_time_order")),
        sa.CheckConstraint(
            "status <> 'CANCELLED_BY_ADMIN' OR cancellation_reason IS NOT NULL",
            name=op.f("ck_bookings_admin_cancel_has_reason"),
        ),
        sa.ForeignKeyConstraint(
            ["user_id"],
            ["users.id"],
            name=op.f("fk_bookings_user_id_users"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["venue_id"],
            ["venues.id"],
            name=op.f("fk_bookings_venue_id_venues"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["sport_id"], ["sports.id"], name=op.f("fk_bookings_sport_id_sports")
        ),
        sa.ForeignKeyConstraint(
            ["no_show_by"], ["users.id"], name=op.f("fk_bookings_no_show_by_users")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_bookings")),
    )
    # Backstops for the venue row lock; they ignore every row that is not CONFIRMED.
    op.create_index(
        op.f("uq_bookings_venue_start_user"),
        "bookings",
        ["venue_id", "start_time", "user_id"],
        unique=True,
        postgresql_where=sa.text("status = 'CONFIRMED'"),
    )
    op.create_index(
        op.f("uq_bookings_venue_start_spot"),
        "bookings",
        ["venue_id", "start_time", "spot_no"],
        unique=True,
        postgresql_where=sa.text("status = 'CONFIRMED'"),
    )
    op.create_index(
        op.f("idx_bookings_user_date_sport"),
        "bookings",
        ["user_id", "booking_date", "sport_id"],
        unique=False,
        postgresql_where=sa.text("status IN ('CONFIRMED', 'NO_SHOW')"),
    )
    op.create_index(
        op.f("idx_bookings_venue_date"),
        "bookings",
        ["venue_id", "booking_date", "status"],
        unique=False,
    )


def downgrade() -> None:
    """Drop bookings and its indexes."""
    op.drop_index(op.f("idx_bookings_venue_date"), table_name="bookings")
    op.drop_index(
        op.f("idx_bookings_user_date_sport"),
        table_name="bookings",
        postgresql_where=sa.text("status IN ('CONFIRMED', 'NO_SHOW')"),
    )
    op.drop_index(
        op.f("uq_bookings_venue_start_spot"),
        table_name="bookings",
        postgresql_where=sa.text("status = 'CONFIRMED'"),
    )
    op.drop_index(
        op.f("uq_bookings_venue_start_user"),
        table_name="bookings",
        postgresql_where=sa.text("status = 'CONFIRMED'"),
    )
    op.drop_table("bookings")
