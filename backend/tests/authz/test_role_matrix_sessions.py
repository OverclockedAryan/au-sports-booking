"""The role matrix for callers outside the four roles, and for sessions whose role changes.

``test_role_matrix.py`` signs in once per role. These tests run every registered row of the same
hand-written table (tests/authz/role_matrix.py) for:

- anonymous callers, expired or forged sessions, and sessions of deleted users: exactly
  ``401 UNAUTHENTICATED`` with both session cookies cleared (auth.md "get_current_user");
- one signed-in user whose role a Super admin changes between requests (promoted, demoted,
  removed, deleted): the very next request follows the new role, without signing in again;
- ``id_approver_roles`` without ``reception_admin``: ID checks refuse Reception admins at once.
"""

from collections.abc import AsyncIterator, Callable

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.session import CSRF_COOKIE, SESSION_COOKIE, create_session_token, new_csrf_token
from app.core.config import AppConfig
from app.db.errors import constraint_name
from app.models.enums import Role, VerificationStatus
from tests.authz.harness import call, is_registered
from tests.authz.role_matrix import (
    ENDPOINTS,
    FORBIDDEN,
    FORBIDDEN_ROLE,
    RECEPTION_ADMIN,
    STUDENT,
    SUPER_ADMIN,
    VIEW_ONLY,
    Endpoint,
)
from tests.conftest import (
    TEST_BASE_URL,
    TEST_COOKIE_DOMAIN,
    ClientAs,
    FreezeTime,
    MakeUser,
    make_test_config,
    parse_set_cookies,
)

pytestmark = pytest.mark.db

UNAUTHENTICATED = {
    "error_code": "UNAUTHENTICATED",
    "message": "Your session has ended. Please sign in again.",
}
OTHER_SECRET = "a-different-jwt-secret-that-is-long-enough-0123456789"  # noqa: S105
APPROVERS_CHECK = "ck_system_settings_id_approver_roles_valid"


def _registered(app: FastAPI) -> list[Endpoint]:
    rows = [endpoint for endpoint in ENDPOINTS if is_registered(app, endpoint)]
    assert rows, "no role-matrix row is registered"
    return rows


def _expected(endpoint: Endpoint, role: str) -> dict[str, str] | None:
    return endpoint.expected_denial(role)


async def _check_role(client: httpx.AsyncClient, rows: list[Endpoint], role: str) -> list[str]:
    problems: list[str] = []
    for endpoint in rows:
        resp = await call(client, endpoint)
        denial = _expected(endpoint, role)
        if denial is None:
            if resp.status_code in (401, 403):
                problems.append(f"{endpoint} as {role}: expected access, got {resp.status_code}")
        elif resp.status_code != 403 or resp.json() != denial:
            problems.append(f"{endpoint} as {role}: expected {denial}, got {resp.status_code}")
    return problems


async def _check_unauthenticated(client: httpx.AsyncClient, rows: list[Endpoint]) -> list[str]:
    problems: list[str] = []
    for endpoint in rows:
        resp = await call(client, endpoint)
        if resp.status_code != 401 or resp.json() != UNAUTHENTICATED:
            problems.append(f"{endpoint}: expected 401, got {resp.status_code} {resp.text[:120]}")
            continue
        cookies = parse_set_cookies(resp.headers.get_list("set-cookie"))
        if set(cookies) != {SESSION_COOKIE, CSRF_COOKIE} or any(
            "max-age=0" not in attributes for _, attributes in cookies.values()
        ):
            problems.append(f"{endpoint}: the 401 did not clear both cookies: {cookies}")
        if resp.headers.get("cache-control") != "no-store":
            problems.append(f"{endpoint}: the 401 is cacheable")
    return problems


@pytest.fixture
async def default_settings_row(db_session: AsyncSession) -> None:
    await db_session.execute(text("INSERT INTO system_settings (id) VALUES (1)"))


@pytest.fixture
async def raw_client(
    test_app: FastAPI, test_config: AppConfig
) -> AsyncIterator[Callable[..., httpx.AsyncClient]]:
    """``raw_client(session=..., csrf=...)``: a browser-like client with chosen cookie values."""
    clients: list[httpx.AsyncClient] = []

    def _make(session: str | None = None, csrf: str | None = None) -> httpx.AsyncClient:
        headers = {"Origin": test_config.CORS_ORIGINS[0]}
        if csrf is not None:
            headers["X-CSRF-Token"] = csrf
        client = httpx.AsyncClient(
            transport=httpx.ASGITransport(app=test_app), base_url=TEST_BASE_URL, headers=headers
        )
        if session is not None:
            client.cookies.set(SESSION_COOKIE, session, domain=TEST_COOKIE_DOMAIN)
        if csrf is not None:
            client.cookies.set(CSRF_COOKIE, csrf, domain=TEST_COOKIE_DOMAIN)
        clients.append(client)
        return client

    try:
        yield _make
    finally:
        for client in clients:
            await client.aclose()


# --- Not signed in --------------------------------------------------------------------------


async def test_every_row_refuses_an_anonymous_caller_with_401(
    default_settings_row: None, test_app: FastAPI, raw_client: Callable[..., httpx.AsyncClient]
) -> None:
    assert await _check_unauthenticated(raw_client(), _registered(test_app)) == []


async def test_every_row_refuses_a_session_signed_with_another_secret(
    default_settings_row: None,
    test_app: FastAPI,
    make_user: MakeUser,
    raw_client: Callable[..., httpx.AsyncClient],
) -> None:
    """A rotated (or guessed) ``JWT_SECRET``: a super_admin's old token is no session at all."""
    admin = await make_user(role=Role.SUPER_ADMIN)
    other = make_test_config(JWT_SECRET=OTHER_SECRET)
    token, jti = create_session_token(admin.id, other)

    client = raw_client(session=token, csrf=new_csrf_token(jti, other))

    assert await _check_unauthenticated(client, _registered(test_app)) == []


async def test_every_row_refuses_an_expired_super_admin_session(
    default_settings_row: None,
    test_app: FastAPI,
    test_config: AppConfig,
    make_user: MakeUser,
    raw_client: Callable[..., httpx.AsyncClient],
    frozen_time: FreezeTime,
) -> None:
    admin = await make_user(role=Role.SUPER_ADMIN)
    with frozen_time("2026-12-01T09:00:00+05:30"):
        token, jti = create_session_token(admin.id, test_config)
    # JWT_EXPIRE_MINUTES (7 days) plus the 30 s leeway have passed.
    frozen_time("2026-12-08T09:00:31+05:30")

    client = raw_client(session=token, csrf=new_csrf_token(jti, test_config))

    assert await _check_unauthenticated(client, _registered(test_app)) == []


async def test_every_row_refuses_the_session_of_a_deleted_super_admin(
    default_settings_row: None,
    test_app: FastAPI,
    db_session: AsyncSession,
    make_user: MakeUser,
    client_as: ClientAs,
) -> None:
    admin = await make_user(role=Role.SUPER_ADMIN)
    client = client_as(admin)
    await db_session.execute(text("DELETE FROM users WHERE id = :id"), {"id": admin.id})

    assert await _check_unauthenticated(client, _registered(test_app)) == []


async def test_every_row_refuses_a_csrf_cookie_replayed_as_the_session(
    default_settings_row: None,
    test_app: FastAPI,
    test_config: AppConfig,
    make_user: MakeUser,
    raw_client: Callable[..., httpx.AsyncClient],
) -> None:
    """Typ swap: the readable ``csrf_token`` value never works as ``au_session``."""
    admin = await make_user(role=Role.SUPER_ADMIN)
    _, jti = create_session_token(admin.id, test_config)
    csrf = new_csrf_token(jti, test_config)

    client = raw_client(session=csrf, csrf=csrf)

    assert await _check_unauthenticated(client, _registered(test_app)) == []


async def test_a_bearer_header_or_query_parameter_is_not_a_session(
    default_settings_row: None,
    test_app: FastAPI,
    test_config: AppConfig,
    make_user: MakeUser,
    raw_client: Callable[..., httpx.AsyncClient],
) -> None:
    """Only the ``au_session`` cookie carries a session; nothing else is read."""
    admin = await make_user(role=Role.SUPER_ADMIN)
    token, _ = create_session_token(admin.id, test_config)
    client = raw_client()

    for endpoint in _registered(test_app):
        if endpoint.method != "GET":
            continue
        resp = await client.get(
            endpoint.url,
            params={SESSION_COOKIE: token},
            headers={"Authorization": f"Bearer {token}", "X-Au-Session": token},
        )
        assert resp.status_code == 401, endpoint


# --- One session, the role changes between requests -----------------------------------------


async def test_a_role_change_applies_to_every_row_on_the_next_request(
    default_settings_row: None,
    test_app: FastAPI,
    db_session: AsyncSession,
    make_user: MakeUser,
    client_as: ClientAs,
) -> None:
    """Promote, demote and remove one signed-in user; the same cookie follows each change."""
    rows = _registered(test_app)
    user = await make_user(role=Role.STUDENT, verification_status=VerificationStatus.APPROVED)
    client = client_as(user)
    assert await _check_role(client, rows, STUDENT) == []

    for role in (RECEPTION_ADMIN, SUPER_ADMIN, VIEW_ONLY, RECEPTION_ADMIN):
        # Staff & roles: staff rows are APPROVED with no expiry (ck_users_staff_always_approved).
        await db_session.execute(
            text(
                "UPDATE users SET role = :role, verification_status = 'APPROVED', "
                "verified_until = NULL WHERE id = :id"
            ),
            {"role": role, "id": user.id},
        )
        assert await _check_role(client, rows, role) == [], role

    # Removed from staff: back to a PENDING student; every admin row answers 403 FORBIDDEN.
    await db_session.execute(
        text("UPDATE users SET role = 'student', verification_status = 'PENDING' WHERE id = :id"),
        {"id": user.id},
    )
    assert await _check_role(client, rows, STUDENT) == []
    for endpoint in rows:
        if endpoint.needs != "students_only":
            resp = await call(client, endpoint)
            assert resp.json() == FORBIDDEN, endpoint

    await db_session.execute(text("DELETE FROM users WHERE id = :id"), {"id": user.id})
    assert await _check_unauthenticated(client, rows) == []


async def test_removing_reception_admin_from_id_approvers_refuses_id_checks_at_once(
    default_settings_row: None,
    test_app: FastAPI,
    db_session: AsyncSession,
    make_user: MakeUser,
    client_as: ClientAs,
) -> None:
    rows = [row for row in _registered(test_app) if row.needs == "review_ids"]
    assert rows
    reception = client_as(await make_user(role=Role.RECEPTION_ADMIN))
    admin = client_as(await make_user(role=Role.SUPER_ADMIN))
    assert await _check_role(reception, rows, RECEPTION_ADMIN) == []

    await db_session.execute(text("UPDATE system_settings SET id_approver_roles = '{super_admin}'"))

    for endpoint in rows:
        resp = await call(reception, endpoint)
        assert (resp.status_code, resp.json()) == (403, FORBIDDEN_ROLE), endpoint
        resp = await call(admin, endpoint)
        assert resp.status_code not in (401, 403), endpoint

    # Listed again: access comes back on the next request.
    await db_session.execute(
        text("UPDATE system_settings SET id_approver_roles = '{super_admin,reception_admin}'")
    )
    assert await _check_role(reception, rows, RECEPTION_ADMIN) == []


async def test_a_multidimensional_id_approver_roles_array_fails_closed(
    default_settings_row: None,
    test_app: FastAPI,
    db_session: AsyncSession,
    make_user: MakeUser,
    client_as: ClientAs,
) -> None:
    """A 2-D array passed the 0007 CHECK (``= ANY`` and ``<@``); since migration 0012 the CHECK
    refuses it. Should one still be stored (the CHECK is dropped inside the test's transaction):
    no crash, and a Reception admin is refused instead of being let in by a misread list."""
    rows = [row for row in _registered(test_app) if row.needs == "review_ids"]
    reception = client_as(await make_user(role=Role.RECEPTION_ADMIN))
    admin = client_as(await make_user(role=Role.SUPER_ADMIN))
    store_2d = text(
        "UPDATE system_settings SET id_approver_roles = '{{super_admin,reception_admin}}'"
    )
    with pytest.raises(IntegrityError) as excinfo:
        async with db_session.begin_nested():
            await db_session.execute(store_2d)
    assert constraint_name(excinfo.value) == APPROVERS_CHECK
    await db_session.execute(text(f"ALTER TABLE system_settings DROP CONSTRAINT {APPROVERS_CHECK}"))
    await db_session.execute(store_2d)

    me = await reception.get("/api/v1/me")
    assert me.status_code == 200
    assert "review_ids" not in me.json()["permissions"]
    assert "review_ids" in (await admin.get("/api/v1/me")).json()["permissions"]
    for endpoint in rows:
        resp = await call(reception, endpoint)
        assert (resp.status_code, resp.json()) == (403, FORBIDDEN_ROLE), endpoint
        assert (await call(admin, endpoint)).status_code not in (401, 403), endpoint


@pytest.mark.parametrize(
    "path",
    [
        "/api/v1/admin/users/",
        "/api/v1//admin/users",
        "/api/v1/admin//users",
        "/api/v1/admin/./users",
        "/api/v1/admin/x/../users",
        "/api/v1/admin/users;x=1",
        "/api/v1/admin/users%2F",
        "/api/v1/admin/%75sers",
        "/API/V1/ADMIN/USERS",
        "/api/v1/admin/users/00000000-0000-4000-8000-000000000001/id-card/..%2F..%2Fetc",
    ],
)
async def test_path_variants_of_admin_routes_never_answer_without_a_session(
    default_settings_row: None, raw_client: Callable[..., httpx.AsyncClient], path: str
) -> None:
    resp = await raw_client().get(path, follow_redirects=False)

    assert resp.status_code in (307, 401, 404), (path, resp.status_code)
    if resp.status_code == 307:
        # A trailing-slash redirect only points at the canonical path, which then needs a session.
        assert resp.headers["location"].endswith("/api/v1/admin/users")
        assert (await raw_client().get(resp.headers["location"])).status_code == 401
    else:
        assert "application/json" in resp.headers["content-type"]
