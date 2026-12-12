"""system_settings.id_approver_roles CHECK: one-dimensional, each role once

Revision ID: 0012
Revises: 0011
Create Date: 2026-12-13 10:00:00.000000

ck_system_settings_id_approver_roles_valid (0007) already keeps super_admin in the list and every
other role but reception_admin out of it. It still let a role be listed twice
('{super_admin,super_admin}') and a multi-dimensional array through, which the shared validator
(app/services/settings_rules.py, 400 INVALID_SETTINGS) rejects. The CHECK now matches the
validator exactly (#45). Rows the old CHECK allowed are first rewritten to the list they meant
(super_admin, plus reception_admin if it was listed), so the upgrade never fails on them.
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0012"
down_revision: str | Sequence[str] | None = "0011"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

CONSTRAINT = "ck_system_settings_id_approver_roles_valid"

# Must equal the CheckConstraint "id_approver_roles_valid" in app/models/system_settings.py.
NEW_CHECK = (
    "array_ndims(id_approver_roles) = 1 "
    "AND id_approver_roles @> ARRAY['super_admin']::text[] "
    "AND id_approver_roles <@ ARRAY['super_admin', 'reception_admin']::text[] "
    "AND cardinality(id_approver_roles) "
    "= CASE WHEN 'reception_admin' = ANY (id_approver_roles) THEN 2 ELSE 1 END"
)
# The CHECK from migration 0007.
OLD_CHECK = (
    "'super_admin' = ANY (id_approver_roles) "
    "AND id_approver_roles <@ ARRAY['super_admin', 'reception_admin']::text[]"
)


def upgrade() -> None:
    """Normalise a stored list the old CHECK allowed, then replace the CHECK."""
    # Under the old CHECK the list holds super_admin and nothing but the two roles, so the new
    # one fails only on a repeated role or a multi-dimensional array.
    op.execute(
        "UPDATE system_settings SET id_approver_roles = CASE "
        "WHEN 'reception_admin' = ANY (id_approver_roles) "
        "THEN ARRAY['super_admin', 'reception_admin']::text[] "
        "ELSE ARRAY['super_admin']::text[] END "
        "WHERE array_ndims(id_approver_roles) <> 1 OR cardinality(id_approver_roles) "
        "<> CASE WHEN 'reception_admin' = ANY (id_approver_roles) THEN 2 ELSE 1 END"
    )
    op.drop_constraint(op.f(CONSTRAINT), "system_settings", type_="check")
    op.create_check_constraint(op.f(CONSTRAINT), "system_settings", NEW_CHECK)


def downgrade() -> None:
    """Restore the 0007 CHECK (every value the new one allows is still valid under it)."""
    op.drop_constraint(op.f(CONSTRAINT), "system_settings", type_="check")
    op.create_check_constraint(op.f(CONSTRAINT), "system_settings", OLD_CHECK)
