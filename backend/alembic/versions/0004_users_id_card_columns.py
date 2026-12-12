"""users id card columns

Revision ID: 0004
Revises: 0003
Create Date: 2026-12-12 00:51:00.301977

ID card photo paths (relative to ID_CARD_STORAGE_DIR), upload and consent times, and the CHECKs
that keep the photos paired, consented and in the random relative WebP path format.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0004"
down_revision: str | Sequence[str] | None = "0003"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Add the id_card_* columns to users and their CHECKs."""
    op.add_column("users", sa.Column("id_card_front_path", sa.Text(), nullable=True))
    op.add_column("users", sa.Column("id_card_back_path", sa.Text(), nullable=True))
    op.add_column(
        "users", sa.Column("id_card_uploaded_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.add_column(
        "users", sa.Column("id_card_consent_at", sa.DateTime(timezone=True), nullable=True)
    )
    op.create_check_constraint(
        op.f("ck_users_id_card_paths_together"),
        "users",
        "(id_card_front_path IS NULL) = (id_card_back_path IS NULL)",
    )
    op.create_check_constraint(
        op.f("ck_users_id_card_requires_consent"),
        "users",
        "id_card_front_path IS NULL OR id_card_consent_at IS NOT NULL",
    )
    op.create_check_constraint(
        op.f("ck_users_id_card_path_format"),
        "users",
        "(id_card_front_path IS NULL OR "
        r"id_card_front_path ~ '^[0-9a-f]{2}/[0-9a-f]{32}\.webp$') "
        "AND (id_card_back_path IS NULL OR "
        r"id_card_back_path ~ '^[0-9a-f]{2}/[0-9a-f]{32}\.webp$')",
    )


def downgrade() -> None:
    """Drop the id_card_* CHECKs and columns from users."""
    op.drop_constraint(op.f("ck_users_id_card_path_format"), "users", type_="check")
    op.drop_constraint(op.f("ck_users_id_card_requires_consent"), "users", type_="check")
    op.drop_constraint(op.f("ck_users_id_card_paths_together"), "users", type_="check")
    op.drop_column("users", "id_card_consent_at")
    op.drop_column("users", "id_card_uploaded_at")
    op.drop_column("users", "id_card_back_path")
    op.drop_column("users", "id_card_front_path")
