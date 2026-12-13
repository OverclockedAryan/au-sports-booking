"""POST /api/v1/auth/google against PostgreSQL: find or create, cookies, body, refusals (#24).

Most tests use ``FakeGoogleVerifier`` (the token checks themselves are in
``tests/unit/test_google_verifier.py``); one end-to-end test runs the real google-auth path with a
locally signed token and stubbed certificates. Expected permissions are written by hand from
permissions.md §4 (default ``id_approver_roles``), never imported from app code.
"""

import logging
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import event, func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.google import GoogleIdentity, InvalidGoogleTokenError, get_google_verifier
from app.auth.session import (
    CSRF_COOKIE,
    SESSION_COOKIE,
    decode_session_token,
    verify_csrf_token,
)
from app.core.config import AppConfig
from app.db.session import get_session
from app.main import create_app
from app.models.enums import Role, VerificationStatus
from app.models.user import User
from app.repositories import users as users_repo
from tests.conftest import TEST_BASE_URL, MakeUser, make_test_config, parse_set_cookies
from tests.fake_google import (
    GOOGLE_PATH,
    CertsAdapter,
    FakeGoogleVerifier,
    au_identity,
    signed_google_token,
    stubbed_verifier,
)

pytestmark = pytest.mark.db

ME_PATH = "/api/v1/me"
ALLOWED_ORIGIN = "http://localhost:5173"
EMAIL = "aarav.p@ahduni.edu.in"
EMAIL_RIYA = "riya.s@ahduni.edu.in"
TOKEN = "header.payload.signature"  # noqa: S105 (the fake verifier ignores it)

DEFAULT_SETTINGS = {
    "opening_time": "08:00",
    "closing_time": "20:00",
    "slot_duration_mins": 60,
    "block_granularity_mins": 15,
    "max_block_series_days": 183,
    "quota_scope": "per_sport",
    "max_courts_per_day": None,
    "enable_self_cancellation": True,
    "self_cancel_cutoff_mins": 30,
    "advance_booking_days": 0,
    "no_show_after_mins": 10,
    "default_daily_quota": 1,
    "walk_in_cutoff_mins": 15,
    "verification_validity_months": 6,
}
STAFF_PERMISSIONS = {
    Role.SUPER_ADMIN: [
        "block_courts",
        "delete_id_photos",
        "manage_bookings",
        "manage_setup",
        "manage_staff",
        "review_ids",
        "view_audit_log",
        "view_bookings",
        "view_dashboard",
        "view_history",
    ],
    Role.RECEPTION_ADMIN: [
        "block_courts",
        "manage_bookings",
        "review_ids",
        "view_bookings",
        "view_dashboard",
        "view_history",
    ],
    Role.VIEW_ONLY: ["view_bookings", "view_dashboard", "view_history"],
}
LONG_AGO = datetime(2026, 1, 5, 4, 30, tzinfo=UTC)


@pytest.fixture(autouse=True)
async def _default_settings(db_session: AsyncSession) -> None:
    """The ``system_settings`` row with its documented defaults."""
    await db_session.execute(text("INSERT INTO system_settings (id) VALUES (1)"))


@pytest.fixture
def verifier(test_app: FastAPI) -> FakeGoogleVerifier:
    """The fake verifier ``test_app`` uses; set ``verifier.result`` to change what it returns."""
    fake = FakeGoogleVerifier()
    test_app.dependency_overrides[get_google_verifier] = lambda: fake
    return fake


@pytest.fixture
async def client(
    test_app: FastAPI, verifier: FakeGoogleVerifier
) -> AsyncIterator[httpx.AsyncClient]:
    """A browser-like client: the SPA's Origin, no cookies until it signs in."""
    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=test_app),
        base_url=TEST_BASE_URL,
        headers={"Origin": ALLOWED_ORIGIN},
    ) as http_client:
        yield http_client


async def _sign_in(client: httpx.AsyncClient, token: str = TOKEN) -> httpx.Response:
    return await client.post(GOOGLE_PATH, json={"id_token": token})


async def _user_by_email(db_session: AsyncSession, email: str) -> User | None:
    statement = select(User).where(User.email == email).execution_options(populate_existing=True)
    return (await db_session.execute(statement)).scalar_one_or_none()


async def _user_count(db_session: AsyncSession) -> int:
    return (await db_session.execute(select(func.count()).select_from(User))).scalar_one()


def _session_cookies(resp: httpx.Response, config: AppConfig) -> tuple[UUID, str]:
    """Check both Set-Cookie headers (#25 attributes); return the session's user id and jti."""
    cookies = parse_set_cookies(resp.headers.get_list("set-cookie"))
    assert set(cookies) == {SESSION_COOKIE, CSRF_COOKIE}
    max_age = f"max-age={config.JWT_EXPIRE_MINUTES * 60}"
    secure = {"secure"} if config.COOKIE_SECURE else set()
    session_value, session_attributes = cookies[SESSION_COOKIE]
    csrf_value, csrf_attributes = cookies[CSRF_COOKIE]
    assert session_attributes == {"httponly", max_age, "path=/", "samesite=lax", *secure}
    assert csrf_attributes == {max_age, "path=/", "samesite=lax", *secure}
    claims = decode_session_token(session_value, config)
    assert claims is not None
    assert verify_csrf_token(csrf_value, claims.jti, config)
    return claims.user_id, claims.jti


def _expected_body(user: User, **overrides: Any) -> dict[str, Any]:
    body: dict[str, Any] = {
        "id": str(user.id),
        "email": user.email,
        "full_name": user.full_name,
        "role": "student",
        "verification_status": "PENDING",
        "verified_until": None,
        "program": None,
        "admission_year": None,
        "onboarding_complete": False,
        "id_card_uploaded_at": None,
        "rejection": None,
        "permissions": [],
        "settings": DEFAULT_SETTINGS,
    }
    body.update(overrides)
    return body


# --- New AU student ----------------------------------------------------------------------------


async def test_new_au_student_is_created_and_signed_in(
    client: httpx.AsyncClient, db_session: AsyncSession, test_config: AppConfig
) -> None:
    before = datetime.now(UTC)

    resp = await _sign_in(client)

    after = datetime.now(UTC)
    assert resp.status_code == 200
    assert resp.headers["cache-control"] == "no-store"
    user = await _user_by_email(db_session, EMAIL)
    assert user is not None
    assert user.role == Role.STUDENT
    assert user.verification_status == VerificationStatus.PENDING
    assert user.full_name == "Aarav Patel"
    assert user.verified_until is None
    assert user.last_sign_in_at is not None
    assert before <= user.last_sign_in_at <= after
    assert resp.json() == _expected_body(user)
    user_id, _ = _session_cookies(resp, test_config)
    assert user_id == user.id


async def test_cookies_are_secure_when_cookie_secure_is_on(db_session: AsyncSession) -> None:
    config = make_test_config(COOKIE_SECURE=True)
    app = create_app(config)

    async def _test_session() -> AsyncIterator[AsyncSession]:
        yield db_session

    app.dependency_overrides[get_session] = _test_session
    app.dependency_overrides[get_google_verifier] = lambda: FakeGoogleVerifier()

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url=TEST_BASE_URL,
        headers={"Origin": ALLOWED_ORIGIN},
    ) as client:
        resp = await _sign_in(client)

    assert resp.status_code == 200
    _session_cookies(resp, config)


async def test_the_new_session_works_for_get_me(client: httpx.AsyncClient) -> None:
    sign_in = await _sign_in(client)

    # The client keeps the Set-Cookie values, as a browser does.
    me = await client.get(ME_PATH)

    assert me.status_code == 200
    assert me.json() == sign_in.json()


@pytest.mark.parametrize(
    ("overrides", "expected"),
    [
        pytest.param({"name": None}, "Aarav Patel", id="given-and-family-name"),
        pytest.param({"name": None, "family_name": None}, "Aarav", id="given-name-only"),
        pytest.param(
            {"name": None, "given_name": None, "family_name": None}, "aarav.p", id="email"
        ),
        pytest.param({"name": "  " + "N" * 300}, "N" * 200, id="trimmed-and-cut"),
    ],
)
async def test_new_user_full_name_fallbacks(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    verifier: FakeGoogleVerifier,
    overrides: dict[str, Any],
    expected: str,
) -> None:
    verifier.result = au_identity(**overrides)

    resp = await _sign_in(client)

    assert resp.status_code == 200
    user = await _user_by_email(db_session, EMAIL)
    assert user is not None
    assert user.full_name == expected
    assert resp.json()["full_name"] == expected


async def test_mixed_case_email_is_stored_and_matched_in_lowercase(
    client: httpx.AsyncClient, db_session: AsyncSession, verifier: FakeGoogleVerifier
) -> None:
    verifier.result = au_identity(email="Aarav.P@AhDuni.edu.in")
    first = await _sign_in(client)
    verifier.result = au_identity(email="AARAV.P@AHDUNI.EDU.IN")
    second = await _sign_in(client)

    assert first.status_code == second.status_code == 200
    assert first.json()["email"] == second.json()["email"] == EMAIL
    assert first.json()["id"] == second.json()["id"]
    rows = (
        await db_session.execute(select(User.email).where(func.lower(User.email) == EMAIL))
    ).scalars()
    assert list(rows) == [EMAIL]


# --- Existing rows -----------------------------------------------------------------------------


async def test_returning_user_keeps_role_status_and_name(
    client: httpx.AsyncClient, db_session: AsyncSession, make_user: MakeUser
) -> None:
    existing = await make_user(
        email=EMAIL,
        full_name="Aarav P. (as edited)",
        verification_status=VerificationStatus.APPROVED,
        last_sign_in_at=LONG_AGO,
    )
    verified_until = existing.verified_until
    count = await _user_count(db_session)

    resp = await _sign_in(client)

    assert resp.status_code == 200
    user = await _user_by_email(db_session, EMAIL)
    assert user is not None
    assert user.id == existing.id
    assert user.role == Role.STUDENT
    assert user.verification_status == VerificationStatus.APPROVED
    assert user.verified_until == verified_until
    assert user.full_name == "Aarav P. (as edited)"
    assert user.last_sign_in_at is not None
    assert user.last_sign_in_at > LONG_AGO
    assert await _user_count(db_session) == count
    assert resp.json()["full_name"] == "Aarav P. (as edited)"
    assert resp.json()["verification_status"] == "APPROVED"


async def test_returning_revoked_student_stays_revoked(
    client: httpx.AsyncClient, db_session: AsyncSession, make_user: MakeUser
) -> None:
    await make_user(email=EMAIL, verification_status=VerificationStatus.REVOKED)

    resp = await _sign_in(client)

    assert resp.status_code == 200
    assert resp.json()["verification_status"] == "REVOKED"


@pytest.mark.parametrize("role", [Role.SUPER_ADMIN, Role.RECEPTION_ADMIN, Role.VIEW_ONLY])
async def test_pre_created_staff_row_keeps_its_role_and_gets_a_name(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    make_user: MakeUser,
    test_config: AppConfig,
    role: Role,
) -> None:
    # Added on Staff & roles: role set, APPROVED, no name, never signed in.
    staff = await make_user(email=EMAIL, role=role, full_name=None, last_sign_in_at=None)

    resp = await _sign_in(client)

    assert resp.status_code == 200
    user = await _user_by_email(db_session, EMAIL)
    assert user is not None
    assert user.id == staff.id
    assert user.role == role
    assert user.verification_status == VerificationStatus.APPROVED
    assert user.full_name == "Aarav Patel"
    assert user.last_sign_in_at is not None
    assert resp.json() == _expected_body(
        user,
        role=role.value,
        verification_status="APPROVED",
        onboarding_complete=True,
        permissions=STAFF_PERMISSIONS[role],
    )
    user_id, _ = _session_cookies(resp, test_config)
    assert user_id == staff.id


async def test_a_blank_full_name_is_filled(
    client: httpx.AsyncClient, db_session: AsyncSession, make_user: MakeUser
) -> None:
    await make_user(email=EMAIL, full_name="   ")

    await _sign_in(client)

    user = await _user_by_email(db_session, EMAIL)
    assert user is not None
    assert user.full_name == "Aarav Patel"


# --- Refusals ----------------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("result", "status", "error_code"),
    [
        pytest.param(InvalidGoogleTokenError(), 401, "UNAUTHENTICATED", id="invalid-token"),
        pytest.param(
            au_identity(email_verified=False), 401, "UNAUTHENTICATED", id="email-unverified"
        ),
        pytest.param(
            au_identity(email="aarav@gmail.com", hosted_domain=None),
            403,
            "DOMAIN_RESTRICTED",
            id="gmail",
        ),
        pytest.param(au_identity(hosted_domain=None), 403, "DOMAIN_RESTRICTED", id="missing-hd"),
        pytest.param(
            au_identity(hosted_domain="gmail.com"), 403, "DOMAIN_RESTRICTED", id="different-hd"
        ),
        pytest.param(
            au_identity(email="x@ahduni.edu.in.evil.com"),
            403,
            "DOMAIN_RESTRICTED",
            id="au-prefix-domain",
        ),
    ],
)
async def test_refused_sign_in_creates_no_row_and_sets_no_cookie(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    verifier: FakeGoogleVerifier,
    result: GoogleIdentity | Exception,
    status: int,
    error_code: str,
) -> None:
    verifier.result = result
    count = await _user_count(db_session)

    resp = await _sign_in(client)

    assert resp.status_code == status
    assert resp.json()["error_code"] == error_code
    assert "set-cookie" not in resp.headers
    assert await _user_count(db_session) == count


async def test_refused_sign_in_leaves_an_existing_user_untouched(
    client: httpx.AsyncClient,
    db_session: AsyncSession,
    make_user: MakeUser,
    verifier: FakeGoogleVerifier,
) -> None:
    await make_user(email=EMAIL, full_name=None, last_sign_in_at=None)
    verifier.result = au_identity(email_verified=False)

    resp = await _sign_in(client)

    assert resp.status_code == 401
    user = await _user_by_email(db_session, EMAIL)
    assert user is not None
    assert user.full_name is None
    assert user.last_sign_in_at is None


# --- Sessions, logs and the real verifier ------------------------------------------------------


async def test_every_sign_in_issues_a_new_session_and_csrf_token(
    client: httpx.AsyncClient, test_config: AppConfig
) -> None:
    first = await _sign_in(client)
    second = await _sign_in(client)  # the client now sends the first session's cookies

    first_user, first_jti = _session_cookies(first, test_config)
    second_user, second_jti = _session_cookies(second, test_config)
    assert first_user == second_user
    assert first_jti != second_jti
    assert first.cookies[CSRF_COOKIE] != second.cookies[CSRF_COOKIE]
    assert client.cookies[SESSION_COOKIE] == second.cookies[SESSION_COOKIE]


async def test_sign_in_logs_the_outcome_and_the_access_line_has_the_user_id(
    client: httpx.AsyncClient, caplog: pytest.LogCaptureFixture
) -> None:
    with caplog.at_level(logging.INFO):
        first = await _sign_in(client)
        await _sign_in(client)

    user_id = first.json()["id"]
    records = [r for r in caplog.records if r.name == "app.services.auth"]
    assert [
        (r.levelno, r.__dict__["outcome"], r.__dict__["user_id"], r.__dict__["role"])
        for r in records
    ] == [(logging.INFO, "ok", user_id, "student")] * 2
    assert [r.__dict__["new_user"] for r in records] == [True, False]
    access = [r for r in caplog.records if r.name == "app.access"]
    assert [r.__dict__["user_id"] for r in access] == [user_id, user_id]
    for record in caplog.records:
        assert EMAIL not in f"{record.getMessage()} {record.__dict__}"
        assert "Aarav Patel" not in f"{record.getMessage()} {record.__dict__}"


async def test_real_google_auth_verification_end_to_end(
    test_app: FastAPI, db_session: AsyncSession, test_config: AppConfig
) -> None:
    # No override: the app's verifier slot holds a real GoogleIdTokenVerifier whose certificates
    # GET is answered from memory.
    test_app.state.google_verifier = stubbed_verifier(CertsAdapter())

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=test_app),
        base_url=TEST_BASE_URL,
        headers={"Origin": ALLOWED_ORIGIN},
    ) as client:
        wrong_aud = await _sign_in(
            client, signed_google_token(aud="other.apps.googleusercontent.com")
        )
        expired = await _sign_in(
            client, signed_google_token(exp=int(datetime.now(UTC).timestamp()) - 3600)
        )
        no_hd = await _sign_in(client, signed_google_token(hd=None))
        assert await _user_by_email(db_session, EMAIL) is None
        ok = await _sign_in(client, signed_google_token())

    assert (wrong_aud.status_code, expired.status_code, no_hd.status_code) == (401, 401, 403)
    for refused in (wrong_aud, expired, no_hd):
        assert "set-cookie" not in refused.headers
    assert ok.status_code == 200
    user = await _user_by_email(db_session, EMAIL)
    assert user is not None
    assert ok.json() == _expected_body(user)
    user_id, _ = _session_cookies(ok, test_config)
    assert user_id == user.id
    assert user.created_at > datetime.now(UTC) - timedelta(minutes=5)


# --- The find-or-create SQL ------------------------------------------------------------------


@pytest.mark.parametrize("existing", [False, True], ids=["new-user", "existing-user"])
async def test_find_or_create_inserts_on_conflict_then_locks_the_row(
    client: httpx.AsyncClient, db_session: AsyncSession, make_user: MakeUser, existing: bool
) -> None:
    if existing:
        await make_user(email=EMAIL)
    statements: list[str] = []

    def _record(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        statements.append(" ".join(statement.split()))

    sync_connection = (await db_session.connection()).sync_connection
    assert sync_connection is not None
    event.listen(sync_connection, "before_cursor_execute", _record)
    try:
        resp = await _sign_in(client)
    finally:
        event.remove(sync_connection, "before_cursor_execute", _record)

    assert resp.status_code == 200
    inserts = [i for i, sql in enumerate(statements) if sql.startswith("INSERT INTO users")]
    locks = [
        i
        for i, sql in enumerate(statements)
        if sql.startswith("SELECT") and "FROM users" in sql and sql.endswith("FOR NO KEY UPDATE")
    ]
    assert len(inserts) == 1
    assert "ON CONFLICT (email) DO NOTHING" in statements[inserts[0]]
    assert len(locks) == 1
    assert "WHERE users.email = " in statements[locks[0]]
    assert inserts[0] < locks[0]


async def test_the_repository_stores_and_matches_a_normalized_email(
    db_session: AsyncSession,
) -> None:
    new_id = await users_repo.insert_user_if_absent(
        db_session,
        email="  Riya.S@AhDuni.edu.in \n",
        full_name="Riya S",
        role=Role.STUDENT,
        verification_status=VerificationStatus.PENDING,
        last_sign_in_at=datetime.now(UTC),
    )
    again = await users_repo.insert_user_if_absent(
        db_session,
        email="RIYA.S@ahduni.edu.in",
        full_name="Someone Else",
        role=Role.STUDENT,
        verification_status=VerificationStatus.PENDING,
        last_sign_in_at=datetime.now(UTC),
    )
    found = await users_repo.get_user_by_email(db_session, " riya.s@AHDUNI.edu.in")

    assert new_id is not None
    assert again is None
    stored = text("SELECT email FROM users WHERE id = :id")
    assert (await db_session.execute(stored, {"id": new_id})).scalar_one() == EMAIL_RIYA
    assert found is not None
    assert found.id == new_id
