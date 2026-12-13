"""The role-matrix table: who may call each staff and students-only endpoint.

Written by hand from docs/03-architecture/permissions.md §2-§4 and api-design.md "Access by Role"
(the endpoint tags), never imported from app code, so a drift between the docs and the code fails
tests/authz/test_role_matrix.py. Plain strings on purpose: no ``Role`` or ``Permission`` import.

The table already lists endpoints that are not built yet; a row runs as soon as its route is
registered and is skipped (and listed in the test summary) until then. Adding an ``/api/v1/admin``
route without a row here fails ``test_every_admin_route_is_in_the_table``.

Expected results, with the default ``id_approver_roles = {super_admin, reception_admin}``:

- a role that holds the permission gets anything except ``401``/``403``. An empty JSON body may
  give ``400``/``404``/``422``: FastAPI runs the permission dependency before it validates the
  body and parameters (it is declared first, see permissions.md §4);
- a staff role without it gets exactly ``403 FORBIDDEN_ROLE``;
- a student on any ``/admin/*`` endpoint gets exactly ``403 FORBIDDEN``;
- staff on a students-only endpoint (``require_roles(Role.STUDENT)``) get exactly
  ``403 FORBIDDEN_ROLE``.

The ID check rows (``review_ids``) **depend on ``id_approver_roles``**
(``Endpoint.depends_on_id_approver_roles``): their allowed roles here are the ones for the default
setting. tests/authz/test_id_approver_roles.py runs the same rows with the setting changed.
"""

import re
from dataclasses import dataclass
from typing import Final

API_PREFIX: Final = "/api/v1"
ADMIN_PREFIX: Final = f"{API_PREFIX}/admin"

STUDENT: Final = "student"
SUPER_ADMIN: Final = "super_admin"
RECEPTION_ADMIN: Final = "reception_admin"
VIEW_ONLY: Final = "view_only"
ROLES: Final = (STUDENT, SUPER_ADMIN, RECEPTION_ADMIN, VIEW_ONLY)
ALL_STAFF: Final = frozenset({SUPER_ADMIN, RECEPTION_ADMIN, VIEW_ONLY})

# The roles that hold each permission (permissions.md §4 table; api-design.md tags: [All staff],
# [SA, RA], [ID approvers] with the default id_approver_roles, [SA]).
STUDENTS_ONLY: Final = "students_only"
# The one permission whose holders come from a setting, not from the role (permissions.md §3):
# rows needing it depend on id_approver_roles, and WHO_HAS gives the default holders.
DEPENDS_ON_ID_APPROVER_ROLES: Final = "review_ids"
WHO_HAS: Final[dict[str, frozenset[str]]] = {
    "view_dashboard": ALL_STAFF,
    "view_bookings": ALL_STAFF,
    "manage_bookings": frozenset({SUPER_ADMIN, RECEPTION_ADMIN}),
    "review_ids": frozenset({SUPER_ADMIN, RECEPTION_ADMIN}),
    "delete_id_photos": frozenset({SUPER_ADMIN}),
    "block_courts": frozenset({SUPER_ADMIN, RECEPTION_ADMIN}),
    "manage_setup": frozenset({SUPER_ADMIN}),
    "manage_staff": frozenset({SUPER_ADMIN}),
    "view_history": ALL_STAFF,
    "view_audit_log": frozenset({SUPER_ADMIN}),
    STUDENTS_ONLY: frozenset({STUDENT}),
}

FORBIDDEN: Final = {"error_code": "FORBIDDEN", "message": "You don't have access to this."}
FORBIDDEN_ROLE: Final = {
    "error_code": "FORBIDDEN_ROLE",
    "message": "You don't have permission to do this.",
}

# Syntactically valid path parameters; no row with these ids exists. Users, bookings and blocks
# have UUID ids; sports, venues and programmes integer ids (database.md).
_UUID: Final = "00000000-0000-4000-8000-000000000001"
_INT: Final = "1"


def route_key(path: str) -> str:
    """A route template without parameter names: ``/users/{user_id}/x`` -> ``/users/{}/x``."""
    return re.sub(r"\{[^}]*\}", "{}", path)


@dataclass(frozen=True, slots=True)
class Endpoint:
    """One row: ``method`` + ``path`` (a template under ``/api/v1``) needs ``needs``."""

    method: str
    path: str
    needs: str
    params: tuple[tuple[str, str], ...] = ()

    @property
    def template(self) -> str:
        """The full route template, e.g. ``/api/v1/admin/blocks/{id}``."""
        return f"{API_PREFIX}{self.path}"

    @property
    def url(self) -> str:
        """A concrete URL with valid ids filled in."""
        return f"{API_PREFIX}{self.path.format(**dict(self.params))}"

    @property
    def key(self) -> tuple[str, str]:
        """Matches a registered route whatever its path parameters are called."""
        return (self.method, route_key(self.template))

    @property
    def allowed(self) -> frozenset[str]:
        return WHO_HAS[self.needs]

    @property
    def depends_on_id_approver_roles(self) -> bool:
        """Whether who may call this follows ``system_settings.id_approver_roles``."""
        return self.needs == DEPENDS_ON_ID_APPROVER_ROLES

    def expected_denial(self, role: str) -> dict[str, str] | None:
        """The exact 403 body ``role`` must get, or ``None`` when ``role`` is allowed."""
        if role in self.allowed:
            return None
        return FORBIDDEN if role == STUDENT else FORBIDDEN_ROLE

    def __str__(self) -> str:
        return f"{self.method} {self.path}"


def _row(method: str, path: str, needs: str, **params: str) -> Endpoint:
    return Endpoint(method, path, needs, tuple(params.items()))


ENDPOINTS: Final[tuple[Endpoint, ...]] = (
    # Home & numbers [All staff]
    _row("GET", "/admin/home", "view_dashboard"),
    _row("GET", "/admin/analytics", "view_dashboard"),
    # Today & bookings
    _row("GET", "/admin/bookings/today", "view_bookings"),
    _row("GET", "/admin/bookings/roster", "view_bookings"),
    _row("POST", "/admin/bookings/{id}/override", "manage_bookings", id=_UUID),
    _row("POST", "/admin/bookings/manual", "manage_bookings"),
    # ID checks [ID approvers]: depends on id_approver_roles (allowed roles shown for the default
    # {super_admin, reception_admin}; tests/authz/test_id_approver_roles.py covers the others).
    _row("GET", "/admin/users", "review_ids"),
    _row("GET", "/admin/users/{id}", "review_ids", id=_UUID),
    _row("POST", "/admin/users/bulk-approve", "review_ids"),
    _row("PATCH", "/admin/users/{id}/status", "review_ids", id=_UUID),
    _row("PATCH", "/admin/users/{id}/verification", "review_ids", id=_UUID),
    _row("GET", "/admin/users/{id}/id-card/{side}", "review_ids", id=_UUID, side="front"),
    # Not an ID check: Super admin only, whatever id_approver_roles says.
    _row("DELETE", "/admin/users/{id}/id-card", "delete_id_photos", id=_UUID),
    # Block courts [SA, RA]
    _row("GET", "/admin/blocks", "block_courts"),
    _row("POST", "/admin/blocks/preview", "block_courts"),
    _row("POST", "/admin/blocks", "block_courts"),
    _row("PATCH", "/admin/blocks/{id}", "block_courts", id=_UUID),
    _row("DELETE", "/admin/blocks/{id}", "block_courts", id=_UUID),
    # Booking rules, courts & spots, programmes [SA]
    _row("GET", "/admin/settings", "manage_setup"),
    _row("PATCH", "/admin/settings", "manage_setup"),
    _row("GET", "/admin/sports", "manage_setup"),
    _row("POST", "/admin/sports", "manage_setup"),
    _row("PATCH", "/admin/sports/{id}", "manage_setup", id=_INT),
    _row("POST", "/admin/venues", "manage_setup"),
    _row("PATCH", "/admin/venues/{id}", "manage_setup", id=_INT),
    _row("GET", "/admin/programs", "manage_setup"),
    _row("POST", "/admin/programs", "manage_setup"),
    _row("PATCH", "/admin/programs/{id}", "manage_setup", id=_INT),
    # Staff & roles [SA]
    _row("GET", "/admin/staff", "manage_staff"),
    _row("POST", "/admin/staff", "manage_staff"),
    _row("PATCH", "/admin/staff/{id}", "manage_staff", id=_UUID),
    _row("DELETE", "/admin/staff/{id}", "manage_staff", id=_UUID),
    # History & activity log
    _row("GET", "/admin/bookings/history", "view_history"),
    _row("GET", "/admin/audit-logs", "view_audit_log"),
    # Students only: staff never book courts or upload ID cards.
    _row("POST", "/bookings", STUDENTS_ONLY),
    _row("POST", "/bookings/{id}/cancel", STUDENTS_ONLY, id=_UUID),
    _row("POST", "/me/onboarding", STUDENTS_ONLY),
)

ENDPOINT_KEYS: Final = frozenset(endpoint.key for endpoint in ENDPOINTS)

# Routes under /api/v1/admin that the matrix cannot call over HTTP: websocket routes and mounts
# whose routes cannot be listed, as "* <full path>". Each needs a reason here and its own access
# test. None exist; an unlisted one fails test_every_admin_route_is_in_the_table.
NON_HTTP_ADMIN_ROUTES: Final[frozenset[str]] = frozenset()
