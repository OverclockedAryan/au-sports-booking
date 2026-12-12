"""Read the SQLSTATE and constraint name of a database error raised through SQLAlchemy/asyncpg.

Kept free of ``app`` imports so the log formatter (``app.core.logging``) can use it without an
import cycle through ``app.core.errors``. ``app.db.errors`` re-exports both functions.
"""

from sqlalchemy.exc import DBAPIError


def _driver_errors(exc: DBAPIError) -> list[BaseException | None]:
    """The asyncpg error and SQLAlchemy's adapter error behind ``exc``, most specific first.

    SQLAlchemy wraps asyncpg's exception: ``exc.driver_exception`` (SQLAlchemy 2.1) is the asyncpg
    ``*ViolationError``, which is also ``exc.orig.__cause__``; ``exc.orig`` is the adapter error.
    """
    candidates: list[BaseException | None] = []
    if exc.orig is not None:
        candidates.append(exc.driver_exception)
        candidates.append(exc.orig.__cause__)
    candidates.append(exc.orig)
    return candidates


def _first_str_attribute(exc: DBAPIError, attribute: str) -> str | None:
    for candidate in _driver_errors(exc):
        value = getattr(candidate, attribute, None)
        if isinstance(value, str) and value:
            return value
    return None


def constraint_name(exc: DBAPIError) -> str | None:
    """Return the name of the constraint an ``IntegrityError`` violated, if PostgreSQL reported one.

    NOT NULL violations have no constraint name, so they return ``None``.
    """
    return _first_str_attribute(exc, "constraint_name")


def sqlstate(exc: DBAPIError) -> str | None:
    """Return the PostgreSQL SQLSTATE of a database error (e.g. ``"23505"``), if known."""
    return _first_str_attribute(exc, "sqlstate")
