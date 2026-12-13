"""six-month renewal: drop programme length and academic year end (ADR-012)

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-13 10:00:00.000000

Everyone renews every 6 months (ADR-012, decision #46, #148). verified_until is approval date +
system_settings.verification_validity_months, never programme length or an academic year end, so:

* verification_validity_months becomes NOT NULL DEFAULT 6 with CHECK BETWEEN 1 AND 60
  (ck_system_settings_validity_months_range, replacing ck_system_settings_validity_positive). An
  existing NULL becomes 6; a value above 60, which the old "> 0" check allowed, becomes 60. The
  backfill is part of this migration because the NOT NULL and the CHECK cannot be added without
  it.
* system_settings.academic_year_end_month / academic_year_end_day and their two CHECKs are
  dropped.
* programs.duration_years and ck_programs_duration_years_range are dropped.

The downgrade re-creates the old columns and CHECKs. Existing programmes get duration_years = 4
through a temporary server default (the old CHECK needs 1..10; ADR-003's usual length), which is
removed again so new rows must give a length as before. The period is kept as it is.
"""

from collections.abc import Sequence

import sqlalchemy as sa
from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0012"
down_revision: str | Sequence[str] | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

DEFAULT_MONTHS = 6
MAX_MONTHS = 60
DOWNGRADE_DURATION_YEARS = 4


def upgrade() -> None:
    """Make the renewal period required and drop the programme-length and year-end inputs."""
    op.execute(
        sa.text(
            "UPDATE system_settings SET verification_validity_months = :default "
            "WHERE verification_validity_months IS NULL"
        ).bindparams(default=DEFAULT_MONTHS)
    )
    op.execute(
        sa.text(
            "UPDATE system_settings SET verification_validity_months = :most "
            "WHERE verification_validity_months > :most"
        ).bindparams(most=MAX_MONTHS)
    )
    op.drop_constraint(
        op.f("ck_system_settings_validity_positive"), "system_settings", type_="check"
    )
    op.alter_column(
        "system_settings",
        "verification_validity_months",
        existing_type=sa.Integer(),
        nullable=False,
        server_default=sa.text("6"),
    )
    op.create_check_constraint(
        op.f("ck_system_settings_validity_months_range"),
        "system_settings",
        "verification_validity_months BETWEEN 1 AND 60",
    )

    op.drop_constraint(op.f("ck_system_settings_year_end_range"), "system_settings", type_="check")
    op.drop_constraint(op.f("ck_system_settings_year_end_pair"), "system_settings", type_="check")
    op.drop_column("system_settings", "academic_year_end_day")
    op.drop_column("system_settings", "academic_year_end_month")

    op.drop_constraint(op.f("ck_programs_duration_years_range"), "programs", type_="check")
    op.drop_column("programs", "duration_years")


def downgrade() -> None:
    """Re-create the programme length and academic year end; the period becomes nullable again."""
    op.add_column(
        "programs",
        sa.Column(
            "duration_years",
            sa.SmallInteger(),
            nullable=False,
            server_default=sa.text(str(DOWNGRADE_DURATION_YEARS)),
        ),
    )
    op.alter_column(
        "programs", "duration_years", existing_type=sa.SmallInteger(), server_default=None
    )
    op.create_check_constraint(
        op.f("ck_programs_duration_years_range"), "programs", "duration_years BETWEEN 1 AND 10"
    )

    op.add_column(
        "system_settings", sa.Column("academic_year_end_month", sa.SmallInteger(), nullable=True)
    )
    op.add_column(
        "system_settings", sa.Column("academic_year_end_day", sa.SmallInteger(), nullable=True)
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
        op.f("ck_system_settings_validity_months_range"), "system_settings", type_="check"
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
