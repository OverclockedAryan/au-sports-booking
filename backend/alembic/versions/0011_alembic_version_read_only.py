"""alembic_version read-only for every role but its owner

Revision ID: 0011
Revises: 0010
Create Date: 2026-12-12 21:00:00.000000

The default privileges from deploy/postgres/init/01-roles.sh give the app role SELECT, INSERT,
UPDATE and DELETE on every table the owner role creates, alembic_version included, so a
compromised API could make the next ``alembic upgrade`` skip or repeat migrations. This revokes
every write privilege on alembic_version from every role except the table's owner (the role the
migrations run as); SELECT stays. Role names are read from the table's ACL, so nothing here
depends on DB_APP_USER. 01-roles.sh re-applies the same REVOKE whenever it is re-run.
"""

from collections.abc import Sequence

from alembic import op

# revision identifiers, used by Alembic.
revision: str = "0011"
down_revision: str | Sequence[str] | None = "0010"
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None

REVOKE_WRITES = """
DO $$
DECLARE
    grantee regrole;
BEGIN
    FOR grantee IN
        SELECT DISTINCT acl.grantee::regrole
        FROM pg_catalog.pg_class AS cls
        CROSS JOIN LATERAL aclexplode(cls.relacl) AS acl
        WHERE cls.oid = 'public.alembic_version'::regclass
          AND acl.grantee <> 0
          AND acl.grantee <> cls.relowner
          AND acl.privilege_type IN ('INSERT', 'UPDATE', 'DELETE', 'TRUNCATE')
    LOOP
        EXECUTE format(
            'REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON public.alembic_version FROM %s', grantee
        );
    END LOOP;
    REVOKE INSERT, UPDATE, DELETE, TRUNCATE ON public.alembic_version FROM PUBLIC;
END
$$;
"""


def upgrade() -> None:
    """Leave other roles only SELECT on alembic_version."""
    op.execute(REVOKE_WRITES)


def downgrade() -> None:
    """Privileges are not restored: re-run 01-roles.sh to grant the app role row access again.

    Downgrading past 0011 and re-running 01-roles.sh is the only way to give the app role write
    access to alembic_version back; nothing in the app needs it.
    """
