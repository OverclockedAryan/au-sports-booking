"""admin_blocks

Revision ID: 0006
Revises: 0005
Create Date: 2026-12-12 00:52:02.266012

Super-admin court blocks: one row per court per IST date; a recurring series is the rows sharing
recurrence_group_id. The EXCLUDE constraint uses btree_gist from 0001 and is NOT DEFERRABLE.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

# revision identifiers, used by Alembic.
revision: str = "0006"
down_revision: str | Sequence[str] | None = "0005"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create admin_blocks, its overlap exclusion constraint and its indexes."""
    op.create_table(
        "admin_blocks",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("venue_id", sa.Integer(), nullable=False),
        sa.Column("recurrence_group_id", sa.Uuid(), nullable=True),
        sa.Column("block_date", sa.Date(), nullable=False),
        sa.Column("start_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("end_time", sa.DateTime(timezone=True), nullable=False),
        sa.Column("reason", sa.Text(), nullable=False),
        sa.Column("created_by", sa.Uuid(), nullable=False),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint("start_time < end_time", name=op.f("ck_admin_blocks_time_order")),
        sa.CheckConstraint(
            "length(btrim(reason)) > 0", name=op.f("ck_admin_blocks_reason_not_blank")
        ),
        postgresql.ExcludeConstraint(
            ("venue_id", "="),
            (sa.text("tstzrange(start_time, end_time)"), "&&"),
            name=op.f("ex_admin_blocks_no_overlap"),
            using="gist",
        ),
        sa.ForeignKeyConstraint(
            ["venue_id"],
            ["venues.id"],
            name=op.f("fk_admin_blocks_venue_id_venues"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["created_by"], ["users.id"], name=op.f("fk_admin_blocks_created_by_users")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_admin_blocks")),
    )
    op.create_index(
        op.f("idx_blocks_venue_date"),
        "admin_blocks",
        ["venue_id", "block_date"],
        unique=False,
    )
    op.create_index(
        op.f("idx_blocks_recurrence_group"),
        "admin_blocks",
        ["recurrence_group_id"],
        unique=False,
        postgresql_where=sa.text("recurrence_group_id IS NOT NULL"),
    )


def downgrade() -> None:
    """Drop admin_blocks with its constraints and indexes."""
    op.drop_index(
        op.f("idx_blocks_recurrence_group"),
        table_name="admin_blocks",
        postgresql_where=sa.text("recurrence_group_id IS NOT NULL"),
    )
    op.drop_index(op.f("idx_blocks_venue_date"), table_name="admin_blocks")
    op.drop_table("admin_blocks")
