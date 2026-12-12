"""Declarative base, naming convention and shared column mixins for every ORM model.

Adding a model:

- Put mixins before ``Base``: ``class User(UUIDPrimaryKey, CreatedAt, Base)``.
- Import the module in ``app/models/__init__.py`` so Alembic and ``Base.metadata`` see the table.
- Names: database.md's explicit ``uq_...`` / ``idx_...`` names go in ``name=`` as written.
  Everything else (primary keys, foreign keys, other unique constraints and indexes) is named by
  ``NAMING_CONVENTION``, e.g. ``fk_venues_sport_id_sports``. A ``CheckConstraint`` gets only the
  suffix, because the ``ck`` convention adds ``ck_<table>_``:
  ``CheckConstraint("capacity >= 1", name="capacity_min")`` becomes ``ck_venues_capacity_min``.
- Every ``Mapped[datetime]`` is ``TIMESTAMPTZ`` through ``type_annotation_map``; never store naive
  datetimes.
"""

import uuid
from datetime import datetime
from typing import Any, ClassVar

from sqlalchemy import DateTime, MetaData, func, text
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column

from app.core.time import now_utc

NAMING_CONVENTION: dict[str, str] = {
    "ix": "ix_%(table_name)s_%(column_0_N_name)s",
    "uq": "uq_%(table_name)s_%(column_0_N_name)s",
    "ck": "ck_%(table_name)s_%(constraint_name)s",
    "fk": "fk_%(table_name)s_%(column_0_name)s_%(referred_table_name)s",
    "pk": "pk_%(table_name)s",
}

# Alembic comparison options, shared by alembic/env.py (`alembic check`, autogenerate) and the
# migration tests so both compare the schema the same way.
COMPARE_OPTIONS: dict[str, bool] = {"compare_type": True, "compare_server_default": True}


class Base(DeclarativeBase):
    """Declarative base shared by every model; ``Base.metadata`` is Alembic's target."""

    metadata = MetaData(naming_convention=NAMING_CONVENTION)
    type_annotation_map: ClassVar[dict[Any, Any]] = {datetime: DateTime(timezone=True)}


class UUIDPrimaryKey:
    """``id UUID PRIMARY KEY``.

    SQLAlchemy inserts (ORM and Core ``insert()``) use the Python default ``uuid4``; only raw SQL
    that omits ``id`` falls back to the server default ``gen_random_uuid()``.
    """

    id: Mapped[uuid.UUID] = mapped_column(
        primary_key=True,
        default=uuid.uuid4,
        server_default=text("gen_random_uuid()"),
    )


class CreatedAt:
    """``created_at TIMESTAMPTZ NOT NULL``.

    SQLAlchemy inserts (ORM and Core ``insert()``) use the Python default ``now_utc``, so frozen
    test clocks apply; only raw SQL that omits the column falls back to the server default.
    """

    created_at: Mapped[datetime] = mapped_column(
        default=now_utc,
        server_default=func.now(),
    )
