"""Six-month renewal: drop programme durations and the academic year end

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-13 10:00:00.000000

ADR-012 (#148): everyone renews every 6 months, so verified_until is approval date +
verification_validity_months and nothing else. The setting becomes NOT NULL DEFAULT 6 (a NULL row,
the old "not set yet", is set to 6; a value a Super admin chose is kept). programs.duration_years
and system_settings.academic_year_end_month / _day are dropped with their CHECKs.

The downgrade restores the columns and CHECKs of 0002 and 0007, except that duration_years comes
back nullable: the dropped lengths cannot be recovered, and inventing one would be a guess.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0013"
down_revision: str | Sequence[str] | None = "0012"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

VALIDITY_MONTHS = 6


def upgrade() -> None:
    """Make verification_validity_months NOT NULL DEFAULT 6; drop the programme-length inputs."""
    op.execute(
        sa.text(
            "UPDATE system_settings SET verification_validity_months = :months "
            "WHERE verification_validity_months IS NULL"
        ).bindparams(months=VALIDITY_MONTHS)
    )
    op.drop_constraint(
        op.f("ck_system_settings_validity_positive"), "system_settings", type_="check"
    )
    op.alter_column(
        "system_settings",
        "verification_validity_months",
        existing_type=sa.Integer(),
        nullable=False,
        server_default=sa.text(str(VALIDITY_MONTHS)),
    )
    op.create_check_constraint(
        op.f("ck_system_settings_validity_positive"),
        "system_settings",
        "verification_validity_months > 0",
    )
    op.drop_constraint(op.f("ck_system_settings_year_end_range"), "system_settings", type_="check")
    op.drop_constraint(op.f("ck_system_settings_year_end_pair"), "system_settings", type_="check")
    op.drop_column("system_settings", "academic_year_end_day")
    op.drop_column("system_settings", "academic_year_end_month")

    op.drop_constraint(op.f("ck_programs_duration_years_range"), "programs", type_="check")
    op.drop_column("programs", "duration_years")


def downgrade() -> None:
    """Restore the columns and CHECKs; duration_years comes back nullable and empty."""
    op.add_column("programs", sa.Column("duration_years", sa.SmallInteger(), nullable=True))
    op.create_check_constraint(
        op.f("ck_programs_duration_years_range"),
        "programs",
        "duration_years BETWEEN 1 AND 10",
    )

    op.add_column(
        "system_settings",
        sa.Column("academic_year_end_month", sa.SmallInteger(), nullable=True),
    )
    op.add_column(
        "system_settings",
        sa.Column("academic_year_end_day", sa.SmallInteger(), nullable=True),
    )
    op.create_check_constraint(
        op.f("ck_system_settings_year_end_pair"),
        "system_settings",
        "(academic_year_end_month IS NULL) = (academic_year_end_day IS NULL)",
    )
    op.create_check_constraint(
        op.f("ck_system_settings_year_end_range"),
        "system_settings",
        "academic_year_end_month IS NULL OR (academic_year_end_month BETWEEN 1 AND 12 "
        "AND academic_year_end_day BETWEEN 1 AND 31)",
    )
    op.drop_constraint(
        op.f("ck_system_settings_validity_positive"), "system_settings", type_="check"
    )
    op.alter_column(
        "system_settings",
        "verification_validity_months",
        existing_type=sa.Integer(),
        nullable=True,
        server_default=None,
    )
    op.create_check_constraint(
        op.f("ck_system_settings_validity_positive"),
        "system_settings",
        "verification_validity_months IS NULL OR verification_validity_months > 0",
    )
