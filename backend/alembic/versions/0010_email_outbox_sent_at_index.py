"""email_outbox sent_at partial index

Revision ID: 0010
Revises: 0009
Create Date: 2026-12-12 14:00:00.000000

The worker's send budget counts rows with status = 'SENT' and sent_at in the last minute and the
last 24 hours (#74). The partial index keeps those counts cheap as the table grows. Autogenerate
does not track the WHERE clause of a partial index, so it is written by hand.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0010"
down_revision: str | Sequence[str] | None = "0009"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add idx_email_outbox_sent_at."""
    op.create_index(
        op.f("idx_email_outbox_sent_at"),
        "email_outbox",
        ["sent_at"],
        unique=False,
        postgresql_where=sa.text("status = 'SENT'"),
    )


def downgrade() -> None:
    """Drop idx_email_outbox_sent_at."""
    op.drop_index(
        op.f("idx_email_outbox_sent_at"),
        table_name="email_outbox",
        postgresql_where=sa.text("status = 'SENT'"),
    )
