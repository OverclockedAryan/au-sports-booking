"""Helpers for reading database errors raised through SQLAlchemy and asyncpg."""

from sqlalchemy.exc import IntegrityError


def constraint_name(exc: IntegrityError) -> str | None:
    """Return the name of the constraint an ``IntegrityError`` violated, if PostgreSQL reported one.

    SQLAlchemy wraps asyncpg's exception: ``exc.driver_exception`` (SQLAlchemy 2.1) is the asyncpg
    ``*ViolationError`` carrying ``constraint_name``, which is also ``exc.orig.__cause__``. NOT NULL
    violations have no constraint name, so they return ``None``.
    """
    candidates: list[BaseException | None] = []
    if exc.orig is not None:
        candidates.append(exc.driver_exception)
        candidates.append(exc.orig.__cause__)
    candidates.append(exc.orig)
    for candidate in candidates:
        name = getattr(candidate, "constraint_name", None)
        if isinstance(name, str) and name:
            return name
    return None
