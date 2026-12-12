"""users

Revision ID: 0003
Revises: 0002
Create Date: 2026-12-12 00:37:36.039765

Students and staff in one table, with the role / verification CHECKs and the rejection columns.
The id_card_* columns come in 0004 (#19).
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0003"
down_revision: str | Sequence[str] | None = "0002"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    """Create users and its indexes."""
    op.create_table(
        "users",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("email", sa.String(length=320), nullable=False),
        sa.Column("full_name", sa.String(length=200), nullable=True),
        sa.Column("program_id", sa.Integer(), nullable=True),
        sa.Column("admission_year", sa.SmallInteger(), nullable=True),
        sa.Column(
            "role", sa.String(length=20), server_default=sa.text("'student'"), nullable=False
        ),
        sa.Column(
            "verification_status",
            sa.String(length=10),
            server_default=sa.text("'PENDING'"),
            nullable=False,
        ),
        sa.Column("verified_until", sa.Date(), nullable=True),
        sa.Column("expiry_reminder_sent_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("approved_by", sa.Uuid(), nullable=True),
        sa.Column("approved_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rejection_code", sa.String(length=30), nullable=True),
        sa.Column("rejection_message", sa.Text(), nullable=True),
        sa.Column("rejected_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("rejected_by", sa.Uuid(), nullable=True),
        sa.Column("last_sign_in_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "created_at",
            sa.DateTime(timezone=True),
            server_default=sa.text("now()"),
            nullable=False,
        ),
        sa.CheckConstraint(
            "role IN ('student', 'super_admin', 'reception_admin', 'view_only')",
            name=op.f("ck_users_role"),
        ),
        sa.CheckConstraint(
            "verification_status IN ('PENDING', 'APPROVED', 'REVOKED', 'EXPIRED')",
            name=op.f("ck_users_verification_status"),
        ),
        sa.CheckConstraint(
            "role <> 'student' OR verification_status <> 'APPROVED' OR verified_until IS NOT NULL",
            name=op.f("ck_users_approved_student_has_expiry"),
        ),
        sa.CheckConstraint(
            "role = 'student' OR (verification_status = 'APPROVED' AND verified_until IS NULL)",
            name=op.f("ck_users_staff_always_approved"),
        ),
        sa.CheckConstraint("email = lower(email)", name=op.f("ck_users_email_lowercase")),
        sa.CheckConstraint(
            "rejection_code IS NULL OR rejection_code IN "
            "('PHOTO_UNCLEAR', 'NOT_AU_ID', 'NAME_MISMATCH', 'PROGRAM_YEAR_MISMATCH', 'OTHER')",
            name=op.f("ck_users_rejection_code"),
        ),
        sa.ForeignKeyConstraint(
            ["program_id"],
            ["programs.id"],
            name=op.f("fk_users_program_id_programs"),
            ondelete="RESTRICT",
        ),
        sa.ForeignKeyConstraint(
            ["approved_by"], ["users.id"], name=op.f("fk_users_approved_by_users")
        ),
        sa.ForeignKeyConstraint(
            ["rejected_by"], ["users.id"], name=op.f("fk_users_rejected_by_users")
        ),
        sa.PrimaryKeyConstraint("id", name=op.f("pk_users")),
        sa.UniqueConstraint("email", name=op.f("uq_users_email")),
    )
    op.create_index(
        op.f("idx_users_status_verified_until"),
        "users",
        ["verification_status", "verified_until"],
        unique=False,
    )
    op.create_index(
        op.f("idx_users_staff"),
        "users",
        ["role"],
        unique=False,
        postgresql_where=sa.text("role <> 'student'"),
    )


def downgrade() -> None:
    """Drop users and its indexes."""
    op.drop_index(
        op.f("idx_users_staff"),
        table_name="users",
        postgresql_where=sa.text("role <> 'student'"),
    )
    op.drop_index(op.f("idx_users_status_verified_until"), table_name="users")
    op.drop_table("users")
