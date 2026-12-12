"""Role-matrix tests: every registered staff and students-only endpoint x the four roles (#28).

The expectations come from tests/authz/role_matrix.py, written from permissions.md and
api-design.md. Rows whose route is not built yet are skipped and listed in the terminal summary
("role matrix: rows skipped until their route is registered"). The harness itself is proven
against stand-in routes in test_role_matrix_harness.py.
"""

import httpx
import pytest
from fastapi import FastAPI

from app.core.config import AppConfig
from app.main import create_app
from tests.authz.harness import (
    PENDING_ROWS,
    admin_routes_missing_from_table,
    is_registered,
    mismatches,
)
from tests.authz.role_matrix import (
    ADMIN_PREFIX,
    API_PREFIX,
    ENDPOINT_KEYS,
    ENDPOINTS,
    ROLES,
    STUDENTS_ONLY,
    WHO_HAS,
    Endpoint,
)

# The permission wire values (permissions.md §4).
PERMISSION_VALUES = {
    "view_dashboard",
    "view_bookings",
    "manage_bookings",
    "review_ids",
    "delete_id_photos",
    "block_courts",
    "manage_setup",
    "manage_staff",
    "view_history",
    "view_audit_log",
}
STUDENT_ONLY_PATHS = {"/api/v1/bookings", "/api/v1/bookings/{id}/cancel", "/api/v1/me/onboarding"}


@pytest.mark.db
@pytest.mark.parametrize("endpoint", ENDPOINTS, ids=str)
async def test_role_matrix(
    endpoint: Endpoint,
    test_app: FastAPI,
    clients_by_role: dict[str, httpx.AsyncClient],
    request: pytest.FixtureRequest,
) -> None:
    if not is_registered(test_app, endpoint):
        request.config.stash.setdefault(PENDING_ROWS, []).append(str(endpoint))
        pytest.skip(f"route not registered yet: {endpoint}")

    assert await mismatches(clients_by_role, endpoint) == []


def test_every_admin_route_is_in_the_table(test_config: AppConfig) -> None:
    """Deny by default: an /api/v1/admin route without a role-matrix row fails CI."""
    assert admin_routes_missing_from_table(create_app(test_config)) == []


# --- The table itself -----------------------------------------------------------------------


def test_table_covers_every_permission_and_role() -> None:
    assert set(WHO_HAS) == PERMISSION_VALUES | {STUDENTS_ONLY}
    assert {endpoint.needs for endpoint in ENDPOINTS} == set(WHO_HAS)
    for allowed in WHO_HAS.values():
        assert allowed <= set(ROLES)


def test_table_rows_are_unique() -> None:
    assert len(ENDPOINT_KEYS) == len(ENDPOINTS)


def test_table_paths_are_admin_or_students_only() -> None:
    for endpoint in ENDPOINTS:
        if endpoint.needs == STUDENTS_ONLY:
            assert endpoint.template in STUDENT_ONLY_PATHS
        else:
            assert endpoint.template.startswith(f"{ADMIN_PREFIX}/")
        assert endpoint.url.startswith(API_PREFIX)
        assert "{" not in endpoint.url, f"{endpoint}: a path parameter has no value"
