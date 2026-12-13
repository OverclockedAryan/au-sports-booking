"""Six-month renewal: drop programme durations and the academic year end

Revision ID: 0013
Revises: 0012
Create Date: 2026-12-13 10:00:00.000000

ADR-012 (#148): everyone renews every 6 months, so verified_until is approval date +
verification_validity_months and nothing else. The setting becomes NOT NULL DEFAULT 6 and
ck_system_settings_validity_positive becomes BETWEEN 1 AND 120: at most 10 years, the same limit
as a typed verified_until (MAX_VERIFIED_UNTIL_YEARS), and small enough that the date arithmetic
can never overflow. Before that, a NULL (the old "not set yet") is set to 6 and a value above 120
to 120; a value a Super admin chose within the range is kept. programs.duration_years and
system_settings.academic_year_end_month / _day are dropped with their CHECKs.

The downgrade restores the columns and CHECKs of 0002 and 0007, except that duration_years comes
back nullable and empty: the dropped lengths cannot be recovered, and inventing one would be a
guess. The code from before this migration declares Program.duration_years as int, so after a
rollback GET /programs and GET /me (for a student with a programme) fail with a 500 until an
operator fills it in, e.g. UPDATE programs SET duration_years = <n>, with the real lengths, before
starting the old code.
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
MAX_VALIDITY_MONTHS = 120
# Must equal the CheckConstraint "validity_positive" in app/models/system_settings.py.
VALIDITY_CHECK = f"verification_validity_months BETWEEN 1 AND {MAX_VALIDITY_MONTHS}"


def upgrade() -> None:
    """Make verification_validity_months NOT NULL DEFAULT 6, 1..120; drop the programme length."""
    # Normalising UPDATE the constraint change below depends on (coding-standards.md rule 6).
    op.execute(
        sa.text(
            "UPDATE system_settings SET verification_validity_months = CASE "
            "WHEN verification_validity_months IS NULL THEN :months ELSE :max_months END "
            "WHERE verification_validity_months IS NULL "
            "OR verification_validity_months > :max_months"
        ).bindparams(months=VALIDITY_MONTHS, max_months=MAX_VALIDITY_MONTHS)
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
        op.f("ck_system_settings_validity_positive"), "system_settings", VALIDITY_CHECK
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
