"""baseline: btree_gist extension

Revision ID: 0001
Revises:
Create Date: 2026-12-12 00:27:08.482740

The admin_blocks overlap EXCLUDE constraint (#16) needs btree_gist (database.md; ADR-008 drops only
the EXCLUDE on bookings). It is a trusted extension since PostgreSQL 13, so the database owner role
can create it. gen_random_uuid() is built into PostgreSQL 16 and needs no extension.
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0001"
down_revision: str | Sequence[str] | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create the btree_gist extension."""
    op.execute("CREATE EXTENSION IF NOT EXISTS btree_gist")


def downgrade() -> None:
    """Drop the btree_gist extension."""
    op.execute("DROP EXTENSION IF EXISTS btree_gist")
