"""Declarative base, naming convention and mixins (compiled DDL only, no database)."""

import uuid
from datetime import UTC, datetime
from typing import Any

import time_machine
from sqlalchemy import CheckConstraint, DateTime, Index, MetaData, String, UniqueConstraint
from sqlalchemy.dialects import postgresql
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column
from sqlalchemy.schema import CreateIndex, CreateTable
from sqlalchemy.sql.schema import CallableColumnDefault

from app.db.base import NAMING_CONVENTION, Base, CreatedAt, UUIDPrimaryKey


# A private base keeps the probe table out of Base.metadata (Alembic's target).
class _ProbeBase(DeclarativeBase):
    metadata = MetaData(naming_convention=NAMING_CONVENTION)
    type_annotation_map = Base.type_annotation_map


class _Probe(UUIDPrimaryKey, CreatedAt, _ProbeBase):
    __tablename__ = "probe"
    __table_args__ = (
        CheckConstraint("label <> ''", name="label_not_empty"),
        UniqueConstraint("label"),
        Index(None, "label", "seen_at"),
    )

    label: Mapped[str] = mapped_column(String(20))
    seen_at: Mapped[datetime | None]


_TABLE = _ProbeBase.metadata.tables["probe"]
_NO_CONTEXT: Any = None  # column defaults ignore the execution context
_PG = postgresql.dialect()  # type: ignore[no-untyped-call]


def _ddl() -> str:
    return str(CreateTable(_TABLE).compile(dialect=_PG))


def test_base_metadata_uses_the_naming_convention() -> None:
    assert Base.metadata.naming_convention == NAMING_CONVENTION


def test_uuid_primary_key_has_python_and_server_defaults() -> None:
    ddl = _ddl()
    assert "id UUID DEFAULT gen_random_uuid() NOT NULL" in ddl
    assert "CONSTRAINT pk_probe PRIMARY KEY (id)" in ddl
    default = _TABLE.c.id.default
    assert isinstance(default, CallableColumnDefault)
    assert isinstance(default.arg(_NO_CONTEXT), uuid.UUID)


def test_created_at_is_timestamptz_with_now_utc_default() -> None:
    assert "created_at TIMESTAMP WITH TIME ZONE DEFAULT now() NOT NULL" in _ddl()
    default = _TABLE.c.created_at.default
    assert isinstance(default, CallableColumnDefault)

    frozen = datetime(2026, 12, 11, 8, 50, tzinfo=UTC)
    with time_machine.travel(frozen, tick=False):
        value = default.arg(_NO_CONTEXT)
    assert value == frozen
    assert value.tzinfo is not None


def test_every_mapped_datetime_is_timezone_aware() -> None:
    column_type = _TABLE.c.seen_at.type
    assert isinstance(column_type, DateTime)
    assert column_type.timezone is True


def test_check_constraints_take_only_the_suffix() -> None:
    assert "CONSTRAINT ck_probe_label_not_empty CHECK (label <> '')" in _ddl()


def test_unnamed_unique_and_index_get_convention_names() -> None:
    assert "CONSTRAINT uq_probe_label UNIQUE (label)" in _ddl()
    (index,) = _TABLE.indexes
    ddl = str(CreateIndex(index).compile(dialect=_PG))
    assert ddl == "CREATE INDEX ix_probe_label_seen_at ON probe (label, seen_at)"


def test_no_model_column_stores_naive_datetimes() -> None:
    import app.models  # noqa: F401  (registers every table)

    naive = [
        f"{table.name}.{column.name}"
        for table in Base.metadata.sorted_tables
        for column in table.columns
        if isinstance(column.type, DateTime) and not column.type.timezone
    ]
    assert naive == []
