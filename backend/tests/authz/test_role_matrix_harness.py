"""The role-matrix harness and the RBAC dependencies, proven against stand-in routes (#28).

These tests register stand-ins at the table's real paths: every row protected as the docs say
(the harness must pass), rows protected wrongly or not at all (it must fail), and the two "next
request" cases from the issue (an ``id_approver_roles`` change and a role change).

In this module ``test_app`` (and so ``client_as`` and ``clients_by_role``) is the app built
without its real routers (``app.main.api_router`` replaced by an empty router), so a real route at
the same path can never answer first. Stand-ins are added after ``create_app``, so its startup
check does not see them.
"""

from collections.abc import AsyncIterator, Callable
from typing import Annotated, Any
from uuid import UUID

import httpx
import pytest
from fastapi import APIRouter, Depends, FastAPI, WebSocket
from pydantic import BaseModel
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.routing import Mount, Route, WebSocketRoute

import app.main
from app.auth.dependencies import CurrentUser
from app.auth.permissions import (
    Permission,
    PermissionDependency,
    RoleDependency,
    require_permission,
    require_roles,
    unprotected_admin_routes,
)
from app.core.config import AppConfig
from app.db.session import get_session
from app.main import create_app
from app.models.enums import Role
from app.models.user import User
from tests.authz.harness import (
    admin_routes_missing_from_table,
    is_registered,
    mismatches,
    registered_routes,
)
from tests.authz.role_matrix import (
    ADMIN_PREFIX,
    API_PREFIX,
    ENDPOINTS,
    FORBIDDEN,
    FORBIDDEN_ROLE,
    RECEPTION_ADMIN,
    STUDENT,
    STUDENTS_ONLY,
    SUPER_ADMIN,
    VIEW_ONLY,
    Endpoint,
)
from tests.conftest import TEST_BASE_URL, ClientAs

OK = {"ok": True}


def _app_without_real_routes(config: AppConfig, monkeypatch: pytest.MonkeyPatch) -> FastAPI:
    """``create_app(config)`` with an empty router in place of ``app.main.api_router``."""
    monkeypatch.setattr(app.main, "api_router", APIRouter())
    return create_app(config)


def _use_session(application: FastAPI, session: AsyncSession) -> FastAPI:
    """Make ``application``'s ``get_session`` yield the test ``db_session``, as conftest does."""

    async def _test_session() -> AsyncIterator[AsyncSession]:
        yield session

    application.dependency_overrides[get_session] = _test_session
    return application


@pytest.fixture
def test_app(
    test_config: AppConfig, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> FastAPI:
    """Overrides tests/conftest.py's ``test_app`` here: the app without its real routes."""
    return _use_session(_app_without_real_routes(test_config, monkeypatch), db_session)


def _endpoint(method: str, path: str) -> Endpoint:
    return next(row for row in ENDPOINTS if row.method == method and row.path == path)


def _add_route(app: FastAPI, method: str, path: str, dependency: Callable[..., Any] | None) -> None:
    """Register a handler returning ``{"ok": true}``, guarded by ``dependency`` if given."""

    async def endpoint() -> dict[str, bool]:
        return OK

    dependencies = [Depends(dependency)] if dependency is not None else []
    app.add_api_route(path, endpoint, methods=[method], dependencies=dependencies)


def _documented_dependency(endpoint: Endpoint) -> PermissionDependency | RoleDependency:
    """How the docs say ``endpoint`` is protected, built with the real dependencies."""
    if endpoint.needs == STUDENTS_ONLY:
        return require_roles(Role.STUDENT)
    return require_permission(Permission(endpoint.needs))


async def _set_role(session: AsyncSession, user_id: UUID, role: str, status: str) -> None:
    await session.execute(
        text("UPDATE users SET role = :role, verification_status = :status WHERE id = :id"),
        {"role": role, "status": status, "id": user_id},
    )


# --- The harness passes for documented protection and fails otherwise -----------------------


@pytest.mark.db
async def test_harness_passes_when_every_row_is_protected_as_documented(
    test_app: FastAPI, clients_by_role: dict[str, httpx.AsyncClient]
) -> None:
    """Every row x every role through require_permission / require_roles and ROLE_PERMISSIONS.

    Covers: staff on the students-only routes get 403 FORBIDDEN_ROLE, a student on every
    /admin route gets 403 FORBIDDEN, and a staff role without the permission 403 FORBIDDEN_ROLE.
    """
    for endpoint in ENDPOINTS:
        _add_route(test_app, endpoint.method, endpoint.template, _documented_dependency(endpoint))

    assert admin_routes_missing_from_table(test_app) == []
    assert unprotected_admin_routes(test_app.routes) == []
    problems: list[str] = []
    for endpoint in ENDPOINTS:
        assert is_registered(test_app, endpoint)
        problems += await mismatches(clients_by_role, endpoint)
    assert problems == []


@pytest.mark.db
async def test_harness_reports_a_route_with_the_wrong_permission(
    test_app: FastAPI, clients_by_role: dict[str, httpx.AsyncClient]
) -> None:
    endpoint = _endpoint("GET", "/admin/staff")
    _add_route(test_app, "GET", endpoint.template, require_permission(Permission.VIEW_DASHBOARD))

    assert await mismatches(clients_by_role, endpoint) == [
        'GET /admin/staff as reception_admin: expected 403 FORBIDDEN_ROLE, got 200 {"ok":true}',
        'GET /admin/staff as view_only: expected 403 FORBIDDEN_ROLE, got 200 {"ok":true}',
    ]


@pytest.mark.db
async def test_harness_reports_an_admin_route_with_no_permission_check(
    test_app: FastAPI, clients_by_role: dict[str, httpx.AsyncClient]
) -> None:
    endpoint = _endpoint("GET", "/admin/home")

    async def home(user: CurrentUser) -> dict[str, bool]:
        return OK

    test_app.add_api_route(endpoint.template, home, methods=["GET"])

    assert unprotected_admin_routes(test_app.routes) == ["GET /api/v1/admin/home"]
    assert await mismatches(clients_by_role, endpoint) == [
        'GET /admin/home as student: expected 403 FORBIDDEN, got 200 {"ok":true}'
    ]


@pytest.mark.db
async def test_harness_reports_a_students_only_route_open_to_staff(
    test_app: FastAPI, clients_by_role: dict[str, httpx.AsyncClient]
) -> None:
    endpoint = _endpoint("POST", "/me/onboarding")
    _add_route(test_app, "POST", endpoint.template, None)

    assert await mismatches(clients_by_role, endpoint) == [
        f'POST /me/onboarding as {role}: expected 403 FORBIDDEN_ROLE, got 200 {{"ok":true}}'
        for role in (SUPER_ADMIN, RECEPTION_ADMIN, VIEW_ONLY)
    ]


def test_an_admin_route_missing_from_the_table_is_reported(
    test_config: AppConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    application = _app_without_real_routes(test_config, monkeypatch)
    view = require_permission(Permission.VIEW_DASHBOARD)
    _add_route(application, "GET", f"{ADMIN_PREFIX}/mystery", view)
    # Same row as GET /admin/home, but a method the table does not list.
    _add_route(application, "POST", f"{ADMIN_PREFIX}/home", view)
    # Parameter names do not matter: this is the GET /admin/users/{id} row.
    _add_route(application, "GET", f"{ADMIN_PREFIX}/users/{{user_id}}", view)
    # Routes from included routers are found with their full path.
    admin = APIRouter(prefix="/admin", dependencies=[Depends(view)])
    admin.add_api_route("/secret", lambda: OK, methods=["GET"])
    api = APIRouter()
    api.include_router(admin)
    application.include_router(api, prefix=API_PREFIX)
    # So are routes inside a mount, and catch-alls that answer under /api/v1/admin.
    application.router.routes.append(
        Mount(API_PREFIX, routes=[Route("/admin/mounted", _starlette_endpoint)])
    )
    _add_route(application, "GET", f"{ADMIN_PREFIX}{{rest:path}}", view)

    assert admin_routes_missing_from_table(application) == [
        "GET /api/v1/admin/mounted",
        "GET /api/v1/admin/mystery",
        "GET /api/v1/admin/secret",
        "GET /api/v1/admin{rest:path}",
        "POST /api/v1/admin/home",
    ]


async def _starlette_endpoint(request: Any) -> None:
    return None


async def _plain_asgi_app(scope: Any, receive: Any, send: Any) -> None:
    """An ASGI app whose routes cannot be listed (like static files)."""


def test_websockets_and_unlistable_mounts_need_an_allow_list_entry(
    test_config: AppConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    application = _app_without_real_routes(test_config, monkeypatch)
    view = require_permission(Permission.VIEW_DASHBOARD)

    async def live(websocket: WebSocket) -> None:
        return None

    application.add_api_websocket_route(f"{ADMIN_PREFIX}/live", live, dependencies=[Depends(view)])
    application.router.routes.append(WebSocketRoute(f"{ADMIN_PREFIX}/ws", _starlette_endpoint))
    application.router.routes.append(Mount(f"{ADMIN_PREFIX}/files", app=_plain_asgi_app))
    application.router.routes.append(Mount(API_PREFIX, app=_plain_asgi_app))
    application.router.routes.append(Mount("/static", app=_plain_asgi_app))

    assert admin_routes_missing_from_table(application) == [
        "* /api/v1",
        "* /api/v1/admin/files",
        "* /api/v1/admin/live",
        "* /api/v1/admin/ws",
    ]
    allowed = frozenset({"* /api/v1", "* /api/v1/admin/live"})
    assert admin_routes_missing_from_table(application, allowed) == [
        "* /api/v1/admin/files",
        "* /api/v1/admin/ws",
    ]


@pytest.mark.db
async def test_stand_ins_never_compete_with_real_routes(
    test_config: AppConfig, db_session: AsyncSession, monkeypatch: pytest.MonkeyPatch
) -> None:
    """A real route at a table path does not hide this module's stand-in at the same path."""
    endpoint = _endpoint("GET", "/admin/users/{id}")
    real_routes = APIRouter()

    async def real_user(
        user_id: UUID,
        user: Annotated[User, Depends(require_permission(Permission.REVIEW_IDS))],
    ) -> dict[str, bool]:
        return {"real": True}

    real_routes.add_api_route("/admin/users/{user_id}", real_user, methods=["GET"])
    monkeypatch.setattr(app.main, "api_router", real_routes)
    full_app = _use_session(create_app(test_config), db_session)
    stand_in_app = _use_session(_app_without_real_routes(test_config, monkeypatch), db_session)
    _add_route(stand_in_app, "GET", endpoint.template, None)

    assert ("GET", "/api/v1/admin/users/{}") in registered_routes(full_app)
    for application, expected_status in ((full_app, 401), (stand_in_app, 200)):
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=application), base_url=TEST_BASE_URL
        ) as client:
            # Signed out: the real route answers 401, the unguarded stand-in 200.
            assert (await client.get(endpoint.url)).status_code == expected_status


# --- Changes apply on the next request ------------------------------------------------------


@pytest.mark.db
async def test_reception_admin_loses_review_ids_on_the_next_request(
    test_app: FastAPI, clients_by_role: dict[str, httpx.AsyncClient], db_session: AsyncSession
) -> None:
    endpoint = _endpoint("PATCH", "/admin/users/{id}/status")
    _add_route(test_app, "PATCH", endpoint.template, require_permission(Permission.REVIEW_IDS))
    reception = clients_by_role[RECEPTION_ADMIN]
    assert (await reception.patch(endpoint.url)).json() == OK

    await db_session.execute(text("UPDATE system_settings SET id_approver_roles = '{super_admin}'"))

    resp = await reception.patch(endpoint.url)
    assert resp.status_code == 403
    assert resp.json() == FORBIDDEN_ROLE
    assert (await clients_by_role[SUPER_ADMIN].patch(endpoint.url)).json() == OK
    assert (await clients_by_role[VIEW_ONLY].patch(endpoint.url)).json() == FORBIDDEN_ROLE
    assert (await clients_by_role[STUDENT].patch(endpoint.url)).json() == FORBIDDEN

    await db_session.execute(
        text("UPDATE system_settings SET id_approver_roles = '{super_admin,reception_admin}'")
    )

    assert (await reception.patch(endpoint.url)).json() == OK


@pytest.mark.db
async def test_a_role_change_applies_on_the_next_request(
    test_app: FastAPI,
    users_by_role: dict[str, User],
    client_as: ClientAs,
    db_session: AsyncSession,
) -> None:
    staff = _endpoint("POST", "/admin/staff")
    blocks = _endpoint("POST", "/admin/blocks")
    bookings = _endpoint("POST", "/bookings")
    _add_route(test_app, "POST", staff.template, require_permission(Permission.MANAGE_STAFF))
    _add_route(test_app, "POST", blocks.template, require_permission(Permission.BLOCK_COURTS))
    _add_route(test_app, "POST", bookings.template, require_roles(Role.STUDENT))
    user = users_by_role[SUPER_ADMIN]
    client = client_as(user)  # the same session cookie throughout: no new sign-in
    assert (await client.post(staff.url)).json() == OK
    assert (await client.post(blocks.url)).json() == OK
    assert (await client.post(bookings.url)).json() == FORBIDDEN_ROLE

    await _set_role(db_session, user.id, "reception_admin", "APPROVED")
    assert (await client.post(staff.url)).json() == FORBIDDEN_ROLE
    assert (await client.post(blocks.url)).json() == OK

    # Removed from staff: back to a pending student.
    await _set_role(db_session, user.id, "student", "PENDING")
    assert (await client.post(staff.url)).json() == FORBIDDEN
    assert (await client.post(blocks.url)).json() == FORBIDDEN
    assert (await client.post(bookings.url)).json() == OK

    await _set_role(db_session, user.id, "super_admin", "APPROVED")
    assert (await client.post(staff.url)).json() == OK
    assert (await client.post(blocks.url)).json() == OK


@pytest.mark.db
async def test_block_courts_follows_the_reception_admin_role_on_every_request(
    test_app: FastAPI,
    users_by_role: dict[str, User],
    client_as: ClientAs,
    db_session: AsyncSession,
) -> None:
    """#146: a Reception admin may block courts whatever ``id_approver_roles`` says, and loses
    it on the next request once demoted to View only."""
    blocks = [_endpoint(method, "/admin/blocks") for method in ("GET", "POST")]
    for endpoint in blocks:
        _add_route(
            test_app,
            endpoint.method,
            endpoint.template,
            require_permission(Permission.BLOCK_COURTS),
        )
    user = users_by_role[RECEPTION_ADMIN]
    client = client_as(user)

    await db_session.execute(text("UPDATE system_settings SET id_approver_roles = '{super_admin}'"))
    for endpoint in blocks:
        assert (await client.request(endpoint.method, endpoint.url)).json() == OK

    await _set_role(db_session, user.id, "view_only", "APPROVED")
    for endpoint in blocks:
        resp = await client.request(endpoint.method, endpoint.url)
        assert (resp.status_code, resp.json()) == (403, FORBIDDEN_ROLE)

    await _set_role(db_session, user.id, "reception_admin", "APPROVED")
    for endpoint in blocks:
        assert (await client.request(endpoint.method, endpoint.url)).json() == OK


# --- Dependency behaviour on real requests --------------------------------------------------


class _SportBody(BaseModel):
    name: str


@pytest.mark.db
async def test_the_permission_check_runs_before_body_validation(
    test_app: FastAPI, clients_by_role: dict[str, httpx.AsyncClient]
) -> None:
    endpoint = _endpoint("POST", "/admin/sports")

    async def create_sport(
        body: _SportBody,
        user: Annotated[User, Depends(require_permission(Permission.MANAGE_SETUP))],
    ) -> dict[str, bool]:
        return OK

    test_app.add_api_route(endpoint.template, create_sport, methods=["POST"])

    for role, expected in ((VIEW_ONLY, FORBIDDEN_ROLE), (STUDENT, FORBIDDEN)):
        resp = await clients_by_role[role].post(endpoint.url, json={})
        assert resp.status_code == 403
        assert resp.json() == expected
    resp = await clients_by_role[SUPER_ADMIN].post(endpoint.url, json={})
    assert resp.status_code == 422
    assert resp.json()["error_code"] == "VALIDATION_ERROR"
    assert unprotected_admin_routes(test_app.routes) == []


@pytest.mark.db
@pytest.mark.parametrize(
    "dependency", [require_permission(Permission.VIEW_DASHBOARD), require_roles(Role.STUDENT)]
)
async def test_signed_out_callers_get_401_not_403(
    test_app: FastAPI, dependency: PermissionDependency | RoleDependency
) -> None:
    _add_route(test_app, "GET", f"{API_PREFIX}/_test/guarded", dependency)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=test_app), base_url=TEST_BASE_URL
    ) as client:
        resp = await client.get(f"{API_PREFIX}/_test/guarded")

    assert resp.status_code == 401
    assert resp.json()["error_code"] == "UNAUTHENTICATED"


@pytest.mark.db
async def test_the_dependency_returns_the_signed_in_user(
    test_app: FastAPI, users_by_role: dict[str, User], client_as: ClientAs
) -> None:
    async def whoami(
        user: Annotated[User, Depends(require_permission(Permission.VIEW_HISTORY))],
    ) -> dict[str, str]:
        return {"id": str(user.id)}

    test_app.add_api_route(f"{ADMIN_PREFIX}/bookings/history", whoami, methods=["GET"])
    user = users_by_role[VIEW_ONLY]

    resp = await client_as(user).get(f"{ADMIN_PREFIX}/bookings/history")

    assert resp.json() == {"id": str(user.id)}
