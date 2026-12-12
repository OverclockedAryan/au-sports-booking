"""programs, sports and venues

Revision ID: 0002
Revises: 0001
Create Date: 2026-12-12 00:33:40.308601

Reference tables only; inserts no rows (seed: #20, programmes are dev-seed only).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0002"
down_revision: str | Sequence[str] | None = "0001"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create programs, sports and venues."""
    op.create_table(
        "programs",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("duration_years", sa.SmallInteger(), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.CheckConstraint(
            "duration_years BETWEEN 1 AND 10",
            name=op.f("ck_programs_duration_years_range"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_programs")),
        sa.UniqueConstraint("name", name=op.f("uq_programs_name")),
    )
    op.create_table(
        "sports",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=50), nullable=False),
        sa.Column("daily_quota_override", sa.Integer(), nullable=True),
        sa.Column("slot_duration_override", sa.Integer(), nullable=True),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.CheckConstraint(
            "daily_quota_override IS NULL OR daily_quota_override >= 1",
            name=op.f("ck_sports_daily_quota_override_positive"),
        ),
        sa.CheckConstraint(
            "slot_duration_override IS NULL OR slot_duration_override > 0",
            name=op.f("ck_sports_slot_duration_override_positive"),
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_sports")),
        sa.UniqueConstraint("name", name=op.f("uq_sports_name")),
    )
    op.create_table(
        "venues",
        sa.Column("id", sa.Integer(), nullable=False),
        sa.Column("sport_id", sa.Integer(), nullable=False),
        sa.Column("name", sa.String(length=100), nullable=False),
        sa.Column("capacity", sa.SmallInteger(), server_default=sa.text("1"), nullable=False),
        sa.Column("is_active", sa.Boolean(), server_default=sa.text("true"), nullable=False),
        sa.CheckConstraint("capacity >= 1", name=op.f("ck_venues_capacity_min")),
        sa.ForeignKeyConstraint(
            ["sport_id"],
            ["sports.id"],
            name=op.f("fk_venues_sport_id_sports"),
            ondelete="RESTRICT",
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_venues")),
        sa.UniqueConstraint("sport_id", "name", name=op.f("uq_venues_sport_id_name")),
    )


def downgrade() -> None:
    """Drop venues, sports and programs."""
    op.drop_table("venues")
    op.drop_table("sports")
    op.drop_table("programs")
