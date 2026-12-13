"""The app-wide IntegrityError handler: documented 409s, generic 500s, no database text (#118)."""

import asyncpg  # type: ignore[import-untyped]
import httpx
import pytest
from fastapi import FastAPI, Request
from sqlalchemy.dialects.postgresql.asyncpg import (
    AsyncAdapt_asyncpg_connection,
    AsyncAdapt_asyncpg_dbapi,
)
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.core.errors import ErrorCode
from app.db.errors import handle_integrity_error
from app.main import create_app
from tests.conftest import make_test_config

_DBAPI = AsyncAdapt_asyncpg_dbapi(asyncpg)  # type: ignore[no-untyped-call]

EMAIL = "aarav.patel@ahduni.edu.in"
LEAKS = ("violates", "DETAIL", "constraint", "duplicate key", "INSERT INTO", EMAIL)


def _integrity_error(error_cls: type[Exception], sqlstate: str, name: str | None) -> IntegrityError:
    """An IntegrityError built the way SQLAlchemy wraps a real asyncpg server error."""
    fields = {
        "C": sqlstate,
        "S": "ERROR",
        "M": f'duplicate key value violates unique constraint "{name}"',
        "D": f"Key (email)=({EMAIL}) already exists.",
    }
    if name is not None:
        fields["n"] = name
    driver_error: Exception = error_cls.new(fields)  # type: ignore[attr-defined]
    try:
        AsyncAdapt_asyncpg_connection._handle_exception_no_connection(_DBAPI, driver_error)
    except Exception as adapter_error:
        wrapped = DBAPIError.instance(
            "INSERT INTO t (email) VALUES ($1)", (EMAIL,), adapter_error, _DBAPI.Error
        )
        assert isinstance(wrapped, IntegrityError)
        return wrapped
    raise AssertionError("the asyncpg adapter did not raise")


UNIQUE = asyncpg.exceptions.UniqueViolationError
EXCLUSION = asyncpg.exceptions.ExclusionViolationError
CHECK = asyncpg.exceptions.CheckViolationError
FOREIGN_KEY = asyncpg.exceptions.ForeignKeyViolationError
NOT_NULL = asyncpg.exceptions.NotNullViolationError

MAPPED = [
    ("uq_bookings_venue_start_user", UNIQUE, "23505", ErrorCode.ALREADY_BOOKED_THIS_SLOT),
    ("uq_bookings_venue_start_spot", UNIQUE, "23505", ErrorCode.SLOT_FULL),
    ("ex_admin_blocks_no_overlap", EXCLUSION, "23P01", ErrorCode.SLOT_UNAVAILABLE),
    ("uq_sports_name", UNIQUE, "23505", ErrorCode.DUPLICATE_RESOURCE),
    ("uq_programs_name", UNIQUE, "23505", ErrorCode.DUPLICATE_RESOURCE),
    ("uq_venues_sport_id_name", UNIQUE, "23505", ErrorCode.DUPLICATE_RESOURCE),
    # A constraint nobody registered still answers 409 rather than leaking a 500.
    ("uq_future_table_name", UNIQUE, "23505", ErrorCode.DUPLICATE_RESOURCE),
]

UNMAPPED = [
    ("ck_venues_capacity_min", CHECK, "23514"),
    ("fk_users_program_id_programs", FOREIGN_KEY, "23503"),
    (None, NOT_NULL, "23502"),
    ("pk_programs", UNIQUE, "23505"),
    ("uq_users_email", UNIQUE, "23505"),
    ("ex_unknown_overlap", EXCLUSION, "23P01"),
]


@pytest.fixture
def app() -> FastAPI:
    return create_app(make_test_config())


def _raising_client(app: FastAPI, exc: Exception) -> httpx.AsyncClient:
    @app.get("/boom")
    async def boom() -> None:
        raise exc

    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver")


def _assert_no_database_text(response: httpx.Response, name: str | None) -> None:
    text = response.text
    for leak in LEAKS:
        assert leak not in text
    if name is not None:
        assert name not in text


@pytest.mark.parametrize(("name", "error_cls", "sqlstate", "code"), MAPPED)
async def test_documented_violations_become_their_409(
    app: FastAPI, name: str, error_cls: type[Exception], sqlstate: str, code: ErrorCode
) -> None:
    async with _raising_client(app, _integrity_error(error_cls, sqlstate, name)) as client:
        response = await client.get("/boom")

    assert response.status_code == 409
    body = response.json()
    assert body["error_code"] == code.value
    assert set(body) == {"error_code", "message"}
    _assert_no_database_text(response, name)


@pytest.mark.parametrize(("name", "error_cls", "sqlstate"), UNMAPPED)
async def test_everything_else_is_the_generic_500_with_a_request_id(
    app: FastAPI, name: str | None, error_cls: type[Exception], sqlstate: str
) -> None:
    async with _raising_client(app, _integrity_error(error_cls, sqlstate, name)) as client:
        response = await client.get("/boom", headers={"X-Request-ID": "req-118"})

    assert response.status_code == 500
    body = response.json()
    assert body["error_code"] == ErrorCode.SERVER_ERROR.value
    assert body["message"] == "Something went wrong. Please try again."
    assert body["request_id"] == response.headers["X-Request-ID"]
    _assert_no_database_text(response, name)


async def test_a_non_database_error_still_reaches_the_generic_500(app: FastAPI) -> None:
    async with _raising_client(app, RuntimeError(f"boom {EMAIL}")) as client:
        response = await client.get("/boom")

    assert response.status_code == 500
    assert response.json()["error_code"] == ErrorCode.SERVER_ERROR.value
    assert EMAIL not in response.text


async def test_the_mapped_409_is_logged_without_row_values(
    app: FastAPI, caplog: pytest.LogCaptureFixture
) -> None:
    exc = _integrity_error(UNIQUE, "23505", "uq_sports_name")
    async with _raising_client(app, exc) as client:
        with caplog.at_level("WARNING", logger="app.db.errors"):
            await client.get("/boom")

    [record] = [r for r in caplog.records if r.name == "app.db.errors"]
    assert "uq_sports_name" in record.getMessage()
    assert EMAIL not in caplog.text
    assert "DETAIL" not in caplog.text


# --- Attacks -------------------------------------------------------------------------------------


async def test_a_message_quoting_a_mapped_constraint_name_cannot_spoof_the_mapping(
    app: FastAPI,
) -> None:
    # A CHECK violation whose text (here, a row value) names a mapped constraint: the mapping
    # reads the constraint attribute only, so this stays the generic 500, not 409 SLOT_FULL.
    exc = _integrity_error(CHECK, "23514", "ck_venues_capacity_min")
    exc.orig.args = ('violates "uq_bookings_venue_start_spot"',)  # type: ignore[union-attr]

    async with _raising_client(app, exc) as client:
        response = await client.get("/boom")

    assert response.status_code == 500
    assert response.json()["error_code"] == ErrorCode.SERVER_ERROR.value


async def test_an_integrity_error_without_a_driver_error_is_the_generic_500(app: FastAPI) -> None:
    exc = IntegrityError("INSERT INTO t (email) VALUES ($1)", (EMAIL,), None)  # type: ignore[arg-type]

    async with _raising_client(app, exc) as client:
        response = await client.get("/boom")

    assert response.status_code == 500
    assert EMAIL not in response.text


async def test_an_integrity_error_inside_an_exception_group_is_a_generic_500_logged_without_rows(
    capsys: pytest.CaptureFixture[str],
) -> None:
    app = create_app(make_test_config())  # after capsys, so the JSON log handler writes to it
    # A TaskGroup wraps its children's errors: the IntegrityError handler does not match the
    # group, so it is the generic 500, and the log must still hide the database text.
    exc = ExceptionGroup("task group", [_integrity_error(UNIQUE, "23505", "uq_users_email")])

    async with _raising_client(app, exc) as client:
        response = await client.get("/boom")

    assert response.status_code == 500
    _assert_no_database_text(response, "uq_users_email")
    out = capsys.readouterr().out
    assert "Unhandled server exception" in out
    assert EMAIL not in out
    assert "DETAIL" not in out


async def test_the_handler_called_with_another_exception_answers_the_generic_500(
    app: FastAPI,
) -> None:
    request = Request({"type": "http", "method": "GET", "path": "/", "headers": [], "app": app})

    response = await handle_integrity_error(request, RuntimeError(EMAIL))

    assert response.status_code == 500
    assert EMAIL not in bytes(response.body).decode()
