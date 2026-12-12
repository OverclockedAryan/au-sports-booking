"""``id_approver_roles`` is the single switch for ID checks (#45; permissions.md §3 and §4).

Expectations are written from the issue and permissions.md, not from app code: Super admins always
get in, Reception admins only while listed, View only never (``403 FORBIDDEN_ROLE``) and students
never (``403 FORBIDDEN``), on every ID check route, from the next request with the same cookie.

The routes are the role-matrix rows marked ``depends_on_id_approver_roles``
(tests/authz/role_matrix.py). A row whose route is not built yet (``POST
/admin/users/bulk-approve``, #41; ``PATCH /admin/users/{id}/verification``, #42) is left out
until its route is registered and then runs here with no change to this file. ``GET
/admin/home`` (#62) returns ``ids_waiting: null`` to staff outside the setting. One follow-up is
skipped until its endpoint exists: ``PATCH /admin/settings`` writing ``SETTINGS_UPDATED`` (#69).
"""

import itertools
import uuid
from collections.abc import Mapping, Sequence
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from fastapi.routing import iter_route_contexts
from sqlalchemy import select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.permissions import Permission, required_permissions
from app.auth.session import SESSION_COOKIE
from app.core.config import AppConfig
from app.core.errors import ApiError, ErrorCode
from app.db.errors import constraint_name
from app.main import create_app
from app.models.audit_log import AuditLog
from app.models.enums import Role, VerificationStatus
from app.models.user import User
from app.repositories.system_settings import get_system_settings_for_update
from app.services.settings_rules import validate_id_approver_roles
from app.storage.id_cards import write_id_card
from tests import imaging
from tests.authz.harness import is_registered
from tests.authz.role_matrix import (
    API_PREFIX,
    ENDPOINTS,
    FORBIDDEN,
    FORBIDDEN_ROLE,
    RECEPTION_ADMIN,
    ROLES,
    STUDENT,
    SUPER_ADMIN,
    VIEW_ONLY,
    Endpoint,
    route_key,
)
from tests.conftest import make_test_config
from tests.factories import make_student
from tests.integration.helpers import expect_violation

CHECK = "ck_system_settings_id_approver_roles_valid"

# The issue's six ID check routes (permissions.md §4 REVIEW_IDS row, plus GET /admin/users/{id}).
ID_CHECK_ROUTES = {
    ("GET", "/admin/users"),
    ("GET", "/admin/users/{id}"),
    ("POST", "/admin/users/bulk-approve"),
    ("PATCH", "/admin/users/{id}/status"),
    ("PATCH", "/admin/users/{id}/verification"),
    ("GET", "/admin/users/{id}/id-card/{side}"),
}
# Super admin only and not tied to the setting (DELETE_ID_PHOTOS).
DELETE_PHOTOS_ROUTE = ("DELETE", "/admin/users/{id}/id-card")

DEFAULT_APPROVERS = [SUPER_ADMIN, RECEPTION_ADMIN]
# Who may use ID checks for each stored value (permissions.md §3).
WITH_DEFAULT = frozenset({SUPER_ADMIN, RECEPTION_ADMIN})
WITH_SUPER_ADMIN_ONLY = frozenset({SUPER_ADMIN})

ID_CHECK_ROWS = tuple(endpoint for endpoint in ENDPOINTS if endpoint.depends_on_id_approver_roles)


def _row(method: str, path: str) -> Endpoint:
    return next(e for e in ENDPOINTS if (e.method, e.path) == (method, path))


# --- Fixtures -------------------------------------------------------------------------------


@pytest.fixture
def storage(tmp_path: Path) -> Path:
    root = tmp_path / "id-cards"
    root.mkdir()
    return root


@pytest.fixture
def test_config(storage: Path) -> AppConfig:
    """The test config with a private ID photo folder, so the photo route can answer ``200``."""
    return make_test_config(ID_CARD_STORAGE_DIR=storage)


@pytest.fixture
async def waiting_student(db_session: AsyncSession, storage: Path, default_settings: None) -> User:
    """A ``PENDING`` student with both ID photos on file: the ID check routes find a target."""
    front = write_id_card(imaging.encode((64, 48), "WEBP"), storage)
    back = write_id_card(imaging.encode((48, 64), "WEBP"), storage)
    return await make_student(
        db_session,
        status=VerificationStatus.PENDING,
        id_card_front_path=front,
        id_card_back_path=back,
    )


@pytest.fixture
def registered_id_rows(test_app: FastAPI) -> tuple[Endpoint, ...]:
    """The ID check rows whose route exists today (all six once #41 and #42 are merged)."""
    rows = tuple(row for row in ID_CHECK_ROWS if is_registered(test_app, row))
    assert rows, "no ID check route is registered"
    return rows


# --- Helpers --------------------------------------------------------------------------------


def _url(endpoint: Endpoint, student_id: uuid.UUID) -> str:
    """The row's URL aimed at ``student_id`` (``{side}`` stays ``front``)."""
    params = dict(endpoint.params)
    if "id" in params:
        params["id"] = str(student_id)
    return f"{API_PREFIX}{endpoint.path.format(**params)}"


async def _call(
    client: httpx.AsyncClient, endpoint: Endpoint, student_id: uuid.UUID
) -> httpx.Response:
    """A GET reads; any other method sends an empty JSON body, which never changes anything (it
    fails validation after the permission check)."""
    if endpoint.method == "GET":
        return await client.get(_url(endpoint, student_id))
    return await client.request(endpoint.method, _url(endpoint, student_id), json={})


def _describe(resp: httpx.Response) -> str:
    content_type = resp.headers.get("content-type", "")
    body = resp.text[:200] if "json" in content_type else f"<{content_type or 'no body'}>"
    return f"{resp.status_code} {body}"


async def _access_problems(
    clients: Mapping[str, httpx.AsyncClient],
    rows: Sequence[Endpoint],
    student_id: uuid.UUID,
    allowed: frozenset[str],
) -> list[str]:
    """Call every row as every role; one line per result that breaks ``allowed``.

    Allowed: a GET answers ``200`` (the student and photos exist), any other method anything but
    ``401``/``403``/``5xx``. Refused: exactly ``403 FORBIDDEN`` for a student, ``403
    FORBIDDEN_ROLE`` for staff.
    """
    problems: list[str] = []
    for endpoint in rows:
        for role in ROLES:
            resp = await _call(clients[role], endpoint, student_id)
            where = f"{endpoint} as {role}"
            if role in allowed:
                if endpoint.method == "GET":
                    ok = resp.status_code == 200
                else:
                    ok = resp.status_code not in (401, 403) and resp.status_code < 500
                if not ok:
                    problems.append(f"{where}: expected access, got {_describe(resp)}")
                continue
            denial = FORBIDDEN if role == STUDENT else FORBIDDEN_ROLE
            if resp.status_code != 403 or resp.json() != denial:
                expected = f"403 {denial['error_code']}"
                problems.append(f"{where}: expected {expected}, got {_describe(resp)}")
    return problems


async def _set_approvers(session: AsyncSession, roles: list[str]) -> None:
    """Save ``id_approver_roles`` the way the settings API (#69) will: validate, then assign.

    The commit only releases the test session's SAVEPOINT; the test still rolls everything back.
    """
    settings = await get_system_settings_for_update(session)
    settings.id_approver_roles = validate_id_approver_roles(roles)
    await session.commit()


async def _permissions(client: httpx.AsyncClient) -> list[str]:
    resp = await client.get(f"{API_PREFIX}/me")
    assert resp.status_code == 200, resp.text
    permissions: list[str] = resp.json()["permissions"]
    return permissions


def _route_permissions(app: FastAPI) -> dict[tuple[str, str], frozenset[Permission]]:
    """``(method, route key) -> every permission the route requires`` for each API route."""
    found: dict[tuple[str, str], frozenset[Permission]] = {}
    for context in iter_route_contexts(app.routes):
        dependant = getattr(context, "dependant", None)
        if context.path is None or dependant is None:
            continue
        for method in context.methods or ():
            found[(method, route_key(context.path))] = required_permissions(dependant)
    return found


# --- The table ------------------------------------------------------------------------------


def test_the_id_check_rows_are_the_six_id_routes() -> None:
    assert {(row.method, row.path) for row in ID_CHECK_ROWS} == ID_CHECK_ROUTES
    for row in ID_CHECK_ROWS:
        assert row.allowed == WITH_DEFAULT

    delete_photos = _row(*DELETE_PHOTOS_ROUTE)
    assert not delete_photos.depends_on_id_approver_roles
    assert delete_photos.allowed == {SUPER_ADMIN}


def test_every_id_route_requires_review_ids_and_nothing_else(test_config: AppConfig) -> None:
    """Each built ID route declares exactly ``REVIEW_IDS``; deleting ID photos exactly
    ``DELETE_ID_PHOTOS``, so it never depends on the setting."""
    by_route = _route_permissions(create_app(test_config))
    built = [row for row in ID_CHECK_ROWS if row.key in by_route]
    # Built before #45: list, detail, approve/reject and the photo stream.
    assert {(row.method, row.path) for row in built} >= {
        ("GET", "/admin/users"),
        ("GET", "/admin/users/{id}"),
        ("PATCH", "/admin/users/{id}/status"),
        ("GET", "/admin/users/{id}/id-card/{side}"),
    }
    for row in built:
        assert by_route[row.key] == {Permission.REVIEW_IDS}, row

    delete_photos = _row(*DELETE_PHOTOS_ROUTE)
    if delete_photos.key in by_route:
        assert by_route[delete_photos.key] == {Permission.DELETE_ID_PHOTOS}


# --- Access follows the setting -------------------------------------------------------------


@pytest.mark.db
async def test_by_default_super_and_reception_admins_use_every_id_route(
    clients_by_role: dict[str, httpx.AsyncClient],
    waiting_student: User,
    registered_id_rows: tuple[Endpoint, ...],
) -> None:
    problems = await _access_problems(
        clients_by_role, registered_id_rows, waiting_student.id, WITH_DEFAULT
    )
    assert problems == []


@pytest.mark.db
async def test_removing_reception_admin_applies_on_the_next_request_with_the_same_cookie(
    db_session: AsyncSession,
    clients_by_role: dict[str, httpx.AsyncClient],
    waiting_student: User,
    registered_id_rows: tuple[Endpoint, ...],
) -> None:
    reception = clients_by_role[RECEPTION_ADMIN]
    cookie = reception.cookies.get(SESSION_COOKIE)
    assert "review_ids" in await _permissions(reception)

    await _set_approvers(db_session, [SUPER_ADMIN])

    problems = await _access_problems(
        clients_by_role, registered_id_rows, waiting_student.id, WITH_SUPER_ADMIN_ONLY
    )
    assert problems == []
    assert "review_ids" not in await _permissions(reception)
    assert "review_ids" in await _permissions(clients_by_role[SUPER_ADMIN])
    assert "review_ids" not in await _permissions(clients_by_role[VIEW_ONLY])
    # No new sign-in: the Reception admin kept the same session cookie throughout.
    assert reception.cookies.get(SESSION_COOKIE) == cookie

    await _set_approvers(db_session, DEFAULT_APPROVERS)

    problems = await _access_problems(
        clients_by_role, registered_id_rows, waiting_student.id, WITH_DEFAULT
    )
    assert problems == []
    assert "review_ids" in await _permissions(reception)
    assert reception.cookies.get(SESSION_COOKIE) == cookie


@pytest.mark.db
@pytest.mark.parametrize(
    ("stored", "allowed"),
    [
        ([], WITH_SUPER_ADMIN_ONLY),
        ([VIEW_ONLY, STUDENT], WITH_SUPER_ADMIN_ONLY),
        ([RECEPTION_ADMIN, VIEW_ONLY], WITH_DEFAULT),
        (["SUPER_ADMIN", "coach", RECEPTION_ADMIN, RECEPTION_ADMIN], WITH_DEFAULT),
    ],
    ids=["empty", "view-only-and-student", "reception-and-view-only", "unknown-and-repeated"],
)
async def test_a_bad_stored_value_keeps_super_admins_in_and_others_out(
    db_session: AsyncSession,
    clients_by_role: dict[str, httpx.AsyncClient],
    waiting_student: User,
    registered_id_rows: tuple[Endpoint, ...],
    stored: list[str],
    allowed: frozenset[str],
) -> None:
    """The defensive read: should a bad list ever be stored, Super admins still count as listed and
    ``view_only``/``student`` (or any unknown value) are ignored, without failing the request.
    The CHECK is dropped inside the test's transaction (rolled back afterwards) to store one."""
    await db_session.execute(text(f"ALTER TABLE system_settings DROP CONSTRAINT {CHECK}"))
    await db_session.execute(
        text("UPDATE system_settings SET id_approver_roles = :roles"), {"roles": stored}
    )
    await db_session.commit()

    problems = await _access_problems(
        clients_by_role, registered_id_rows, waiting_student.id, allowed
    )
    assert problems == []
    assert "review_ids" in await _permissions(clients_by_role[SUPER_ADMIN])
    assert "review_ids" not in await _permissions(clients_by_role[VIEW_ONLY])


# --- The validator and the CHECK ------------------------------------------------------------


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ([SUPER_ADMIN], [SUPER_ADMIN]),
        ([SUPER_ADMIN, RECEPTION_ADMIN], [SUPER_ADMIN, RECEPTION_ADMIN]),
        # Saved in one order whatever the order sent, so the same choice is stored the same way.
        ([RECEPTION_ADMIN, SUPER_ADMIN], [SUPER_ADMIN, RECEPTION_ADMIN]),
        ((SUPER_ADMIN,), [SUPER_ADMIN]),
        ([Role.SUPER_ADMIN, Role.RECEPTION_ADMIN], [SUPER_ADMIN, RECEPTION_ADMIN]),
    ],
)
def test_the_validator_accepts_super_admin_with_or_without_reception_admin(
    value: object, expected: list[str]
) -> None:
    result = validate_id_approver_roles(value)

    assert result == expected
    assert all(type(role) is str for role in result)


@pytest.mark.parametrize(
    "value",
    [
        # From the issue.
        [],
        [RECEPTION_ADMIN],
        [SUPER_ADMIN, VIEW_ONLY],
        [STUDENT],
        [SUPER_ADMIN, SUPER_ADMIN],
        [SUPER_ADMIN, RECEPTION_ADMIN, RECEPTION_ADMIN],
        # Other roles, spellings and shapes.
        [VIEW_ONLY],
        [SUPER_ADMIN, STUDENT],
        [SUPER_ADMIN, RECEPTION_ADMIN, VIEW_ONLY],
        ["SUPER_ADMIN"],
        [" super_admin"],
        [SUPER_ADMIN, "coach"],
        [SUPER_ADMIN, None],
        [SUPER_ADMIN, 1],
        [[SUPER_ADMIN]],
        SUPER_ADMIN,
        None,
        {SUPER_ADMIN},
        {SUPER_ADMIN: True},
    ],
    ids=repr,
)
def test_the_validator_rejects_anything_else_with_invalid_settings(value: object) -> None:
    with pytest.raises(ApiError) as excinfo:
        validate_id_approver_roles(value)

    error = excinfo.value
    assert (error.status_code, error.error_code) == (400, ErrorCode.INVALID_SETTINGS)
    # The same sentence as the Booking rules page's mock (frontend/src/mocks/handlers).
    assert error.message == "ID approvers must include Super admin and may add Reception admin."


@pytest.mark.db
@pytest.mark.parametrize(
    "roles",
    [
        "{}",
        "{reception_admin}",
        "{super_admin,view_only}",
        "{student}",
        "{super_admin,super_admin}",
        "{super_admin,reception_admin,reception_admin}",
        "{super_admin,NULL}",
        "{{super_admin},{reception_admin}}",
    ],
)
async def test_the_check_rejects_a_direct_bad_update(
    db_session: AsyncSession, default_settings: None, roles: str
) -> None:
    async with expect_violation(db_session, CHECK):
        await db_session.execute(
            # An array literal, so NULL elements and nested arrays can be written.
            text("UPDATE system_settings SET id_approver_roles = CAST(:roles AS text)::text[]"),
            {"roles": roles},
        )


@pytest.mark.db
async def test_the_check_and_the_validator_agree_on_every_short_list(
    db_session: AsyncSession, default_settings: None
) -> None:
    """Every list of up to three roles is stored by the database exactly when the validator
    accepts it, so a value the API lets through never fails the CHECK (a ``500``)."""
    disagreements: list[str] = []
    for length in range(4):
        for roles in itertools.product(ROLES, repeat=length):
            try:
                validate_id_approver_roles(list(roles))
                valid = True
            except ApiError:
                valid = False
            try:
                async with db_session.begin_nested():
                    await db_session.execute(
                        text("UPDATE system_settings SET id_approver_roles = :roles"),
                        {"roles": list(roles)},
                    )
                stored = True
            except IntegrityError as exc:
                assert constraint_name(exc) == CHECK
                stored = False
            if valid != stored:
                disagreements.append(f"{list(roles)}: validator {valid}, database {stored}")
    assert disagreements == []


# --- Home follows the setting too -----------------------------------------------------------


@pytest.mark.db
async def test_admin_home_shows_ids_waiting_only_to_id_approvers(
    db_session: AsyncSession,
    clients_by_role: dict[str, httpx.AsyncClient],
) -> None:
    """#62: ``GET /admin/home`` sends ``ids_waiting: null`` to staff who can't act on it
    (api-design.md "Home & Numbers": every key is present, a card the role can't use is
    ``null``), from the next request with the same cookie."""
    home = _row("GET", "/admin/home")

    async def card_shown(role: str) -> bool:
        resp = await clients_by_role[role].get(home.url)
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert "ids_waiting" in body
        return body["ids_waiting"] is not None

    assert await card_shown(SUPER_ADMIN)
    assert await card_shown(RECEPTION_ADMIN)
    assert not await card_shown(VIEW_ONLY)

    await _set_approvers(db_session, [SUPER_ADMIN])

    assert await card_shown(SUPER_ADMIN)
    assert not await card_shown(RECEPTION_ADMIN)
    assert not await card_shown(VIEW_ONLY)


# --- Follow-up: runs as soon as its endpoint exists -----------------------------------------


@pytest.mark.db
async def test_changing_the_setting_through_the_api_is_validated_and_audited(
    test_app: FastAPI,
    db_session: AsyncSession,
    users_by_role: dict[str, User],
    clients_by_role: dict[str, httpx.AsyncClient],
    waiting_student: User,
    registered_id_rows: tuple[Endpoint, ...],
) -> None:
    """#69: ``PATCH /admin/settings`` refuses a bad list with ``400 INVALID_SETTINGS`` (nothing
    saved) and records a good change as ``SETTINGS_UPDATED`` with before/after (logging.md)."""
    patch_settings = _row("PATCH", "/admin/settings")
    if not is_registered(test_app, patch_settings):
        pytest.skip("PATCH /admin/settings is not built yet (#69)")
    super_admin = clients_by_role[SUPER_ADMIN]

    for bad in ([], [RECEPTION_ADMIN], [SUPER_ADMIN, VIEW_ONLY], [STUDENT], [SUPER_ADMIN] * 2):
        resp = await super_admin.patch(patch_settings.url, json={"id_approver_roles": bad})
        assert resp.status_code == 400, (bad, resp.text)
        assert resp.json()["error_code"] == "INVALID_SETTINGS"
    settings = await get_system_settings_for_update(db_session)
    assert settings.id_approver_roles == DEFAULT_APPROVERS

    resp = await super_admin.patch(patch_settings.url, json={"id_approver_roles": [SUPER_ADMIN]})
    assert resp.status_code == 200, resp.text

    problems = await _access_problems(
        clients_by_role, registered_id_rows, waiting_student.id, WITH_SUPER_ADMIN_ONLY
    )
    assert problems == []
    rows = (
        await db_session.scalars(select(AuditLog).where(AuditLog.action_type == "SETTINGS_UPDATED"))
    ).all()
    assert len(rows) == 1
    audit = rows[0]
    assert (audit.actor_id, audit.target_type, audit.target_id) == (
        users_by_role[SUPER_ADMIN].id,
        "system_settings",
        "1",
    )
    assert audit.details["before"]["id_approver_roles"] == DEFAULT_APPROVERS
    assert audit.details["after"]["id_approver_roles"] == [SUPER_ADMIN]
