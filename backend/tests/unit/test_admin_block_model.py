"""AdminBlock table metadata and compiled DDL (no database)."""

from sqlalchemy import CheckConstraint, ForeignKeyConstraint
from sqlalchemy.dialects import postgresql
from sqlalchemy.dialects.postgresql import ExcludeConstraint
from sqlalchemy.schema import CreateIndex, CreateTable

import app.models  # noqa: F401  (registers every table)
from app.db.base import Base

_PG = postgresql.dialect()  # type: ignore[no-untyped-call]
_TABLE = Base.metadata.tables["admin_blocks"]


def _ddl() -> str:
    return " ".join(str(CreateTable(_TABLE).compile(dialect=_PG)).split())


def test_columns_in_order_with_nullability() -> None:
    assert [(column.name, column.nullable) for column in _TABLE.columns] == [
        ("id", False),
        ("venue_id", False),
        ("recurrence_group_id", True),
        ("block_date", False),
        ("start_time", False),
        ("end_time", False),
        ("reason", False),
        ("created_by", False),
        ("created_at", False),
    ]


def test_column_types() -> None:
    ddl = _ddl()
    for fragment in (
        "id UUID DEFAULT gen_random_uuid() NOT NULL",
        "venue_id INTEGER NOT NULL",
        "recurrence_group_id UUID,",
        "block_date DATE NOT NULL",
        "start_time TIMESTAMP WITH TIME ZONE NOT NULL",
        "end_time TIMESTAMP WITH TIME ZONE NOT NULL",
        "reason TEXT NOT NULL",
        "created_by UUID NOT NULL",
        "created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL",
    ):
        assert fragment in ddl


def test_check_constraints() -> None:
    checks = {
        str(constraint.name): str(constraint.sqltext)
        for constraint in _TABLE.constraints
        if isinstance(constraint, CheckConstraint)
    }
    assert checks == {
        "ck_admin_blocks_time_order": "start_time < end_time",
        "ck_admin_blocks_reason_not_blank": "length(btrim(reason)) > 0",
    }


def test_foreign_keys() -> None:
    foreign_keys = {
        str(constraint.name): (constraint.referred_table.name, constraint.ondelete)
        for constraint in _TABLE.constraints
        if isinstance(constraint, ForeignKeyConstraint)
    }
    assert foreign_keys == {
        "fk_admin_blocks_venue_id_venues": ("venues", "RESTRICT"),
        "fk_admin_blocks_created_by_users": ("users", None),
    }


def test_overlap_exclusion_constraint() -> None:
    (exclude,) = (c for c in _TABLE.constraints if isinstance(c, ExcludeConstraint))

    assert exclude.name == "ex_admin_blocks_no_overlap"  # no naming-convention prefix
    assert exclude.deferrable is None  # no DEFERRABLE clause: NOT DEFERRABLE
    assert exclude.initially is None
    assert (
        "CONSTRAINT ex_admin_blocks_no_overlap EXCLUDE USING gist "
        "(venue_id WITH =, tstzrange(start_time, end_time) WITH &&)"
    ) in _ddl()


def test_indexes() -> None:
    ddl = {
        str(index.name): " ".join(str(CreateIndex(index).compile(dialect=_PG)).split())
        for index in _TABLE.indexes
    }
    assert ddl == {
        "idx_blocks_venue_date": (
            "CREATE INDEX idx_blocks_venue_date ON admin_blocks (venue_id, block_date)"
        ),
        "idx_blocks_recurrence_group": (
            "CREATE INDEX idx_blocks_recurrence_group ON admin_blocks (recurrence_group_id) "
            "WHERE recurrence_group_id IS NOT NULL"
        ),
    }
