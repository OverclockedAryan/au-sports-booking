"""system_settings

Revision ID: 0007
Revises: 0006
Create Date: 2026-12-12 00:50:41.861363

The singleton booking-rules row. Every default is a server default, so
INSERT INTO system_settings (id) VALUES (1) yields the documented defaults; the verification-expiry
values have no default and stay NULL until decided. Inserts no row (the seed does, #20).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0007"
down_revision: str | Sequence[str] | None = "0006"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create system_settings."""
    op.create_table(
        "system_settings",
        sa.Column("id", sa.Integer(), autoincrement=False, nullable=False),
        sa.Column("opening_time", sa.Time(), server_default=sa.text("'08:00'"), nullable=False),
        sa.Column("closing_time", sa.Time(), server_default=sa.text("'20:00'"), nullable=False),
        sa.Column("slot_duration_mins", sa.Integer(), server_default=sa.text("60"), nullable=False),
        sa.Column(
            "block_granularity_mins", sa.Integer(), server_default=sa.text("15"), nullable=False
        ),
        sa.Column(
            "max_block_series_days", sa.Integer(), server_default=sa.text("183"), nullable=False
        ),
        sa.Column(
            "quota_scope",
            sa.String(length=10),
            server_default=sa.text("'per_sport'"),
            nullable=False,
        ),
        sa.Column("default_daily_quota", sa.Integer(), server_default=sa.text("1"), nullable=False),
        sa.Column("max_courts_per_day", sa.Integer(), nullable=True),
        sa.Column(
            "walk_in_cutoff_mins", sa.Integer(), server_default=sa.text("15"), nullable=False
        ),
        sa.Column(
            "enable_self_cancellation",
            sa.Boolean(),
            server_default=sa.text("true"),
            nullable=False,
        ),
        sa.Column(
            "self_cancel_cutoff_mins", sa.Integer(), server_default=sa.text("30"), nullable=False
        ),
        sa.Column(
            "advance_booking_days", sa.Integer(), server_default=sa.text("0"), nullable=False
        ),
        sa.Column("no_show_after_mins", sa.Integer(), server_default=sa.text("10"), nullable=False),
        sa.Column(
            "id_approver_roles",
            postgresql.ARRAY(sa.Text()),
            server_default=sa.text("'{super_admin,reception_admin}'"),
            nullable=False,
        ),
        sa.Column("verification_validity_months", sa.Integer(), nullable=True),
        sa.Column("academic_year_end_month", sa.SmallInteger(), nullable=True),
        sa.Column("academic_year_end_day", sa.SmallInteger(), nullable=True),
        sa.Column(
            "expiry_reminder_days", sa.Integer(), server_default=sa.text("30"), nullable=False
        ),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.Column(
            "updated_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("id = 1", name=op.f("ck_system_settings_singleton")),
        sa.CheckConstraint(
            "quota_scope IN ('per_sport', 'per_court')",
            name=op.f("ck_system_settings_quota_scope"),
        ),
        sa.CheckConstraint(
            "'super_admin' = ANY (id_approver_roles) "
            "AND id_approver_roles <@ ARRAY['super_admin', 'reception_admin']::text[]",
            name=op.f("ck_system_settings_id_approver_roles_valid"),
        ),
        sa.CheckConstraint(
            "opening_time < closing_time", name=op.f("ck_system_settings_hours_order")
        ),
        sa.CheckConstraint(
            "slot_duration_mins > 0 AND block_granularity_mins > 0 AND max_block_series_days > 0",
            name=op.f("ck_system_settings_positive_durations"),
        ),
        sa.CheckConstraint(
            "walk_in_cutoff_mins >= 0 AND self_cancel_cutoff_mins >= 0 "
            "AND advance_booking_days >= 0 AND no_show_after_mins >= 0 "
            "AND expiry_reminder_days >= 0",
            name=op.f("ck_system_settings_non_negative"),
        ),
        sa.CheckConstraint(
            "default_daily_quota >= 1 AND (max_courts_per_day IS NULL OR max_courts_per_day >= 1)",
            name=op.f("ck_system_settings_quota_positive"),
        ),
        sa.CheckConstraint(
            "verification_validity_months IS NULL OR verification_validity_months > 0",
            name=op.f("ck_system_settings_validity_positive"),
        ),
        sa.CheckConstraint(
            "(academic_year_end_month IS NULL) = (academic_year_end_day IS NULL)",
            name=op.f("ck_system_settings_year_end_pair"),
        ),
        sa.CheckConstraint(
            "academic_year_end_month IS NULL OR (academic_year_end_month BETWEEN 1 AND 12 "
            "AND academic_year_end_day BETWEEN 1 AND 31)",
            name=op.f("ck_system_settings_year_end_range"),
        ),
        sa.ForeignKeyConstraint(
            ["updated_by"], ["users.id"], name=op.f("fk_system_settings_updated_by_users")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_system_settings")),
    )


def downgrade() -> None:
    """Drop system_settings."""
    op.drop_table("system_settings")
