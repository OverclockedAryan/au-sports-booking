"""constraint_name(), sqlstate() and map_integrity_error() on asyncpg-backed IntegrityErrors."""

import asyncpg  # type: ignore[import-untyped]
import pytest
from sqlalchemy.dialects.postgresql.asyncpg import (
    AsyncAdapt_asyncpg_connection,
    AsyncAdapt_asyncpg_dbapi,
)
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.core.errors import ERROR_STATUS, ApiError, ErrorCode
from app.db.errors import (
    CALLER_HANDLED_CONSTRAINTS,
    CONSTRAINT_ERRORS,
    DUPLICATE_RESOURCE_ERROR,
    UNIQUE_VIOLATION,
    constraint_name,
    map_integrity_error,
    sqlstate,
)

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


# --- sqlstate() and map_integrity_error() ---------------------------------------------------


def _violation(error_cls: type[Exception], code: str, name: str | None) -> IntegrityError:
    return _through_sqlalchemy(_asyncpg_error(error_cls, code, name))


def test_reads_the_sqlstate_from_a_real_asyncpg_error() -> None:
    exc = _violation(asyncpg.exceptions.UniqueViolationError, "23505", "uq_users_email")
    assert sqlstate(exc) == UNIQUE_VIOLATION
    assert sqlstate(_integrity_error(None)) is None


@pytest.mark.parametrize(
    ("error_cls", "code", "name", "status", "error_code", "message"),
    [
        (
            asyncpg.exceptions.UniqueViolationError,
            "23505",
            "uq_bookings_venue_start_user",
            409,
            ErrorCode.ALREADY_BOOKED_THIS_SLOT,
            "You already have a spot at this time.",
        ),
        (
            asyncpg.exceptions.UniqueViolationError,
            "23505",
            "uq_bookings_venue_start_spot",
            409,
            ErrorCode.SLOT_FULL,
            "Sorry, that spot just went.",
        ),
        (
            asyncpg.exceptions.ExclusionViolationError,
            "23P01",
            "ex_admin_blocks_no_overlap",
            409,
            ErrorCode.SLOT_UNAVAILABLE,
            "This overlaps another block on the same court.",
        ),
        (
            asyncpg.exceptions.UniqueViolationError,
            "23505",
            "uq_sports_name",
            409,
            ErrorCode.DUPLICATE_RESOURCE,
            "That name is already used.",
        ),
        (
            asyncpg.exceptions.UniqueViolationError,
            "23505",
            "uq_venues_sport_id_name",
            409,
            ErrorCode.DUPLICATE_RESOURCE,
            "That name is already used.",
        ),
    ],
)
def test_maps_documented_violations(
    error_cls: type[Exception],
    code: str,
    name: str,
    status: int,
    error_code: ErrorCode,
    message: str,
) -> None:
    mapped = map_integrity_error(_violation(error_cls, code, name))

    assert isinstance(mapped, ApiError)
    assert (mapped.status_code, mapped.error_code, mapped.message) == (status, error_code, message)
    assert mapped.details is None


@pytest.mark.parametrize(
    ("error_cls", "code", "name"),
    [
        (asyncpg.exceptions.CheckViolationError, "23514", "ck_venues_capacity_min"),
        (asyncpg.exceptions.ForeignKeyViolationError, "23503", "fk_venues_sport_id_sports"),
        (asyncpg.exceptions.NotNullViolationError, "23502", None),
        # An exclusion constraint the registry does not know is not guessed at.
        (asyncpg.exceptions.ExclusionViolationError, "23P01", "ex_example_overlap"),
        # A unique constraint its callers handle (sign-in, Staff & roles), not a duplicate name.
        (asyncpg.exceptions.UniqueViolationError, "23505", "uq_users_email"),
        # A primary key clash is a bug, never "That name is already used."
        (asyncpg.exceptions.UniqueViolationError, "23505", "pk_users"),
        (asyncpg.exceptions.UniqueViolationError, "23505", "pk_bookings"),
    ],
)
def test_other_integrity_errors_are_not_mapped(
    error_cls: type[Exception], code: str, name: str | None
) -> None:
    assert map_integrity_error(_violation(error_cls, code, name)) is None


def test_unique_violation_without_a_name_is_a_duplicate() -> None:
    mapped = map_integrity_error(_violation(asyncpg.exceptions.UniqueViolationError, "23505", None))
    assert mapped is not None
    assert mapped.error_code is ErrorCode.DUPLICATE_RESOURCE


def test_mapped_message_never_contains_database_details() -> None:
    error = _asyncpg_error(
        asyncpg.exceptions.UniqueViolationError, "23505", "uq_bookings_venue_start_spot"
    )
    mapped = map_integrity_error(_through_sqlalchemy(error))

    assert mapped is not None
    assert "uq_bookings" not in mapped.message
    assert "violation" not in mapped.message


def test_registry_statuses_match_the_documented_codes() -> None:
    entries = [*CONSTRAINT_ERRORS.values(), DUPLICATE_RESOURCE_ERROR]
    for status, error_code, message in entries:
        assert status == ERROR_STATUS[error_code]
        assert message.endswith(".")
    assert set(CONSTRAINT_ERRORS) == {
        "uq_bookings_venue_start_user",
        "uq_bookings_venue_start_spot",
        "ex_admin_blocks_no_overlap",
    }
    assert {"uq_users_email"} == CALLER_HANDLED_CONSTRAINTS
    assert not CALLER_HANDLED_CONSTRAINTS & set(CONSTRAINT_ERRORS)
