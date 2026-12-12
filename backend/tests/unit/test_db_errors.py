"""constraint_name() reads the violated constraint from asyncpg-backed IntegrityErrors."""

import asyncpg  # type: ignore[import-untyped]
import pytest
from sqlalchemy.dialects.postgresql.asyncpg import (
    AsyncAdapt_asyncpg_connection,
    AsyncAdapt_asyncpg_dbapi,
)
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.db.errors import constraint_name

_DBAPI = AsyncAdapt_asyncpg_dbapi(asyncpg)  # type: ignore[no-untyped-call]


def _through_sqlalchemy(driver_error: Exception) -> IntegrityError:
    """Wrap an asyncpg error the way SQLAlchemy's asyncpg dialect does when a statement fails."""
    try:
        AsyncAdapt_asyncpg_connection._handle_exception_no_connection(_DBAPI, driver_error)
    except Exception as adapter_error:
        wrapped = DBAPIError.instance("INSERT INTO t VALUES (1)", {}, adapter_error, _DBAPI.Error)
        assert isinstance(wrapped, IntegrityError)
        return wrapped
    raise AssertionError("the asyncpg adapter did not raise")


def _asyncpg_error(error_cls: type[Exception], sqlstate: str, name: str | None) -> Exception:
    """Build an asyncpg error from protocol fields, as asyncpg does for a server error."""
    fields = {"C": sqlstate, "M": "violation", "S": "ERROR"}
    if name is not None:
        fields["n"] = name
    error: Exception = error_cls.new(fields)  # type: ignore[attr-defined]
    return error


@pytest.mark.parametrize(
    ("error_cls", "sqlstate", "name"),
    [
        (asyncpg.exceptions.UniqueViolationError, "23505", "uq_users_email"),
        (asyncpg.exceptions.CheckViolationError, "23514", "ck_venues_capacity_min"),
        (asyncpg.exceptions.ForeignKeyViolationError, "23503", "fk_venues_sport_id_sports"),
        (asyncpg.exceptions.ExclusionViolationError, "23P01", "ex_example_overlap"),
    ],
)
def test_reads_the_name_from_a_real_asyncpg_error(
    error_cls: type[Exception], sqlstate: str, name: str
) -> None:
    exc = _through_sqlalchemy(_asyncpg_error(error_cls, sqlstate, name))
    assert constraint_name(exc) == name


def test_not_null_violation_has_no_name() -> None:
    error = _asyncpg_error(asyncpg.exceptions.NotNullViolationError, "23502", None)
    assert constraint_name(_through_sqlalchemy(error)) is None


class _AsyncpgViolation(Exception):
    """Stands in for asyncpg's *ViolationError, which carries ``constraint_name``."""

    def __init__(self, name: str | None) -> None:
        super().__init__("violation")
        self.constraint_name = name


def _integrity_error(cause: BaseException | None) -> IntegrityError:
    adapter_error = Exception("adapter error")
    adapter_error.__cause__ = cause
    return IntegrityError("INSERT INTO t VALUES (1)", {}, adapter_error)


def test_falls_back_to_the_cause_of_the_adapter_error() -> None:
    exc = _integrity_error(_AsyncpgViolation("uq_programs_name"))
    assert constraint_name(exc) == "uq_programs_name"


def test_returns_none_without_a_constraint_name() -> None:
    assert constraint_name(_integrity_error(_AsyncpgViolation(None))) is None
    assert constraint_name(_integrity_error(None)) is None
