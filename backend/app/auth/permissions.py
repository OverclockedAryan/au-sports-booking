"""The role -> permission map and the RBAC dependencies (permissions.md §4, ADR-009).

Endpoints declare *what* they need, never which roles::

    @router.post("/admin/blocks", status_code=201)
    async def create_block(
        body: BlockCreate,
        user: Annotated[User, Depends(require_permission(Permission.BLOCK_COURTS))],
    ) -> ...: ...

``ROLE_PERMISSIONS`` is the only place that turns roles into permissions; ``REVIEW_IDS`` is added
for the roles in ``system_settings.id_approver_roles``. The user (``get_current_user``) and the
settings row (``get_settings``) are read from PostgreSQL on every request, so a role or
``id_approver_roles`` change applies on the next request. Route handlers never compare role
strings themselves.

Deny by default: every route that can answer a URL under ``/api/v1/admin`` needs a
``require_permission`` dependency (on the route, its router, or anywhere in its dependency tree).
``create_app`` and the app's startup refuse to run otherwise (``assert_admin_routes_protected``).
"""

import re
from collections.abc import Iterator, Mapping, Sequence
from enum import StrEnum
from types import MappingProxyType
from typing import Annotated, Any, Final

from fastapi import Depends
from fastapi.routing import iter_route_contexts
from starlette.routing import BaseRoute, Host, Mount, compile_path

from app.api.deps import get_settings
from app.auth.dependencies import get_current_user
from app.core.errors import ApiError, ErrorCode
from app.models.enums import STAFF_ROLES, Role
from app.models.system_settings import SystemSettings
from app.models.user import User

__all__ = [
    "ADMIN_PATH_PREFIX",
    "ALL_STAFF",
    "FORBIDDEN_MESSAGE",
    "FORBIDDEN_ROLE_MESSAGE",
    "ROLE_PERMISSIONS",
    "STAFF_ROLES",
    "Permission",
    "PermissionDependency",
    "Role",
    "RoleDependency",
    "assert_admin_routes_protected",
    "effective_id_approver_roles",
    "permissions_for",
    "require_permission",
    "require_roles",
    "required_permissions",
    "unprotected_admin_routes",
]

# A student (or any other non-staff caller) on a staff-only endpoint.
FORBIDDEN_MESSAGE: Final = "You don't have access to this."
# A staff role without the permission, or staff on a student-only endpoint.
FORBIDDEN_ROLE_MESSAGE: Final = "You don't have permission to do this."

ADMIN_PATH_PREFIX: Final = "/api/v1/admin"


class Permission(StrEnum):
    """What an endpoint needs. The lowercase values are the ``GET /me`` ``permissions`` items."""

    VIEW_DASHBOARD = "view_dashboard"
    VIEW_BOOKINGS = "view_bookings"
    MANAGE_BOOKINGS = "manage_bookings"
    REVIEW_IDS = "review_ids"
    DELETE_ID_PHOTOS = "delete_id_photos"
    BLOCK_COURTS = "block_courts"
    MANAGE_SETUP = "manage_setup"
    MANAGE_STAFF = "manage_staff"
    VIEW_HISTORY = "view_history"
    VIEW_AUDIT_LOG = "view_audit_log"


ALL_STAFF: Final = frozenset(
    {Permission.VIEW_DASHBOARD, Permission.VIEW_BOOKINGS, Permission.VIEW_HISTORY}
)
"""Permissions every staff role holds."""

ROLE_PERMISSIONS: Final[Mapping[Role, frozenset[Permission]]] = MappingProxyType(
    {
        Role.STUDENT: frozenset(),
        Role.VIEW_ONLY: ALL_STAFF,
        Role.RECEPTION_ADMIN: ALL_STAFF | {Permission.MANAGE_BOOKINGS, Permission.BLOCK_COURTS},
        Role.SUPER_ADMIN: ALL_STAFF
        | {
            Permission.MANAGE_BOOKINGS,
            Permission.DELETE_ID_PHOTOS,
            Permission.BLOCK_COURTS,
            Permission.MANAGE_SETUP,
            Permission.MANAGE_STAFF,
            Permission.VIEW_AUDIT_LOG,
        },
    }
)
"""The fixed permissions of each role (permissions.md §2, §4).

``REVIEW_IDS`` is in none of them: ``permissions_for`` adds it for the roles in
``id_approver_roles``. Must equal ``docs/03-architecture/role-permissions.json`` (a test checks).
"""


def effective_id_approver_roles(settings: SystemSettings) -> frozenset[Role]:
    """The roles that hold ``REVIEW_IDS``: a defensive read of ``settings.id_approver_roles``.

    ``super_admin`` always counts, listed or not, and ``reception_admin`` counts while listed.
    Any other value (unknown, or a role that may never approve IDs such as ``view_only``) is
    ignored rather than failing the request; ``ck_system_settings_id_approver_roles_valid``
    already keeps such values out of the row. Permission checks use this, never
    ``SystemSettings.approver_roles``, which raises on an unknown value.
    """
    roles = {Role.SUPER_ADMIN}
    if Role.RECEPTION_ADMIN.value in (settings.id_approver_roles or ()):
        roles.add(Role.RECEPTION_ADMIN)
    return frozenset(roles)


def permissions_for(user: User, settings: SystemSettings) -> frozenset[Permission]:
    """The effective permissions of ``user``, as sent in ``GET /me`` ``permissions``.

    The role's fixed permissions plus ``REVIEW_IDS`` when the role is an ID approver
    (``effective_id_approver_roles(settings)``). Students, and any role missing from
    ``ROLE_PERMISSIONS``, get none.
    """
    permissions = set(ROLE_PERMISSIONS.get(user.role, frozenset()))
    if user.role in effective_id_approver_roles(settings):
        permissions.add(Permission.REVIEW_IDS)
    return frozenset(permissions)


class PermissionDependency:
    """The ``Depends()`` target made by ``require_permission``.

    ``__required_permissions__`` is the marker the startup check and the role-matrix tests read.
    """

    def __init__(self, permissions: frozenset[Permission]) -> None:
        self.__required_permissions__: Final = permissions

    def __repr__(self) -> str:
        return f"require_permission({', '.join(sorted(self.__required_permissions__))})"

    async def __call__(
        self,
        user: Annotated[User, Depends(get_current_user)],
        settings: Annotated[SystemSettings, Depends(get_settings)],
    ) -> User:
        if not user.is_staff:
            # Students are outside the staff matrix: the generic 403 on every staff endpoint.
            raise ApiError(403, ErrorCode.FORBIDDEN, FORBIDDEN_MESSAGE)
        if not self.__required_permissions__ <= permissions_for(user, settings):
            raise ApiError(403, ErrorCode.FORBIDDEN_ROLE, FORBIDDEN_ROLE_MESSAGE)
        return user


class RoleDependency:
    """The ``Depends()`` target made by ``require_roles``; marker ``__required_roles__``."""

    def __init__(self, roles: frozenset[Role]) -> None:
        self.__required_roles__: Final = roles

    def __repr__(self) -> str:
        return f"require_roles({', '.join(sorted(self.__required_roles__))})"

    async def __call__(self, user: Annotated[User, Depends(get_current_user)]) -> User:
        if user.role in self.__required_roles__:
            return user
        if user.is_staff:
            raise ApiError(403, ErrorCode.FORBIDDEN_ROLE, FORBIDDEN_ROLE_MESSAGE)
        raise ApiError(403, ErrorCode.FORBIDDEN, FORBIDDEN_MESSAGE)


def require_permission(*needed: Permission) -> PermissionDependency:
    """A dependency that admits only staff holding **every** permission in ``needed``.

    It resolves to the signed-in ``User``. Denied: a student gets ``403 FORBIDDEN`` ("You don't
    have access to this."), a staff role without a permission ``403 FORBIDDEN_ROLE`` ("You don't
    have permission to do this."). Not signed in: ``401 UNAUTHENTICATED`` from
    ``get_current_user``.

    FastAPI runs dependencies before it validates path, query and body parameters, so a refused
    caller with a well-formed request gets the ``403``, not a ``422``. Not always, though: a body
    that is not valid JSON fails (``422``) before any dependency runs, and dependencies declared
    before this one run, and can fail, first. Declare it in the route's or router's
    ``dependencies=[...]`` (those run first) or as the handler's first dependency.
    """
    if not needed:
        raise ValueError("require_permission() needs at least one Permission")
    return PermissionDependency(frozenset(Permission(permission) for permission in needed))


def require_roles(*roles: Role) -> RoleDependency:
    """A dependency that admits only the given roles, for role-only checks such as "students only".

    ``require_roles(Role.STUDENT)`` guards ``POST /bookings``, ``POST /bookings/{id}/cancel`` and
    ``POST /me/onboarding``. Denied: staff get ``403 FORBIDDEN_ROLE``, anyone else
    ``403 FORBIDDEN``. Staff endpoints use ``require_permission`` instead.
    """
    if not roles:
        raise ValueError("require_roles() needs at least one Role")
    return RoleDependency(frozenset(Role(role) for role in roles))


def required_permissions(dependant: Any) -> frozenset[Permission]:
    """Every permission a FastAPI ``Dependant`` requires, from its whole dependency tree.

    Route-level and router-level ``dependencies=[...]`` are part of a route's dependant, so they
    count too.
    """
    found: set[Permission] = set()
    stack = [dependant]
    while stack:
        current = stack.pop()
        found |= getattr(current.call, "__required_permissions__", frozenset())
        stack.extend(current.dependencies)
    return frozenset(found)


# URLs that any route able to answer under /api/v1/admin should match, for paths whose parameters
# or catch-alls (e.g. "/api/v1/admin{rest:path}", "/{rest:path}") hide the prefix.
_ADMIN_PROBES: Final = (ADMIN_PATH_PREFIX, f"{ADMIN_PATH_PREFIX}/x")
_ADMIN_SEGMENTS: Final = ADMIN_PATH_PREFIX.split("/")
_PATH_PARAM: Final = re.compile(r"\{[^}]*\}")


def _is_admin_path(path: str) -> bool:
    return path == ADMIN_PATH_PREFIX or path.startswith(f"{ADMIN_PATH_PREFIX}/")


def _admin_candidate(template: str) -> str:
    """``template`` with each parameter set to the ``/api/v1/admin`` segment at its position.

    ``/api/v1/{section}/home`` -> ``/api/v1/admin/home``; parameters past the prefix get ``x``.
    """
    filled: list[str] = []
    for index, segment in enumerate(template.split("/")):
        value = _ADMIN_SEGMENTS[index] if index < len(_ADMIN_SEGMENTS) else "x"
        filled.append(_PATH_PARAM.sub(value, segment))
    return "/".join(filled)


def _answers_under_admin(template: str) -> bool:
    """Whether a URL under ``/api/v1/admin`` can match the full path ``template``."""
    regex = compile_path(template)[0]
    if any(regex.match(probe) for probe in _ADMIN_PROBES):
        return True
    candidate = _admin_candidate(template)
    return _is_admin_path(candidate) and regex.match(candidate) is not None


def _admin_routes(routes: Sequence[BaseRoute], prefix: str = "") -> Iterator[tuple[str, Any]]:
    """``("METHODS path", dependant or None)`` for each route that can answer under the prefix.

    Mounts (including sub-apps) and hosts that could reach ``/api/v1/admin`` are searched with
    their path added; one whose routes cannot be listed (a plain ASGI app, static files) is
    returned itself, with no dependant.
    """
    for context in iter_route_contexts(routes):
        original = context.original_route
        if isinstance(original, Mount | Host):
            if isinstance(original, Mount):
                path = prefix + (context.path or "")
                if not _answers_under_admin(f"{path}/{{path:path}}"):
                    continue
                label = f"* {path or '/'}"
            else:  # a Host matches every path on its host name
                path = prefix
                label = f"* host {original.host} {path or '/'}"
            children: Sequence[BaseRoute] = getattr(context, "routes", None) or []
            if children:
                yield from _admin_routes(children, path)
            else:
                yield label, None
            continue
        if context.path is None:
            continue
        path = prefix + context.path
        if _answers_under_admin(path):
            methods = ",".join(sorted(context.methods or ())) or "*"
            yield f"{methods} {path}", getattr(context, "dependant", None)


def unprotected_admin_routes(routes: Sequence[BaseRoute]) -> list[str]:
    """``"METHODS path"`` for each route that can answer under ``/api/v1/admin`` unprotected.

    Covered: routes from included routers (with their full path), routes inside mounts, sub-apps
    and hosts that could reach the prefix, and routes whose parameters or catch-alls can match it
    (``/api/v1/{section}/home``, ``/api/v1/admin{rest:path}``). A route that cannot carry
    dependencies (a plain Starlette route or websocket) and a mount whose routes cannot be listed
    are always unprotected. ``*`` stands for "any method".
    """
    return [
        label
        for label, dependant in _admin_routes(routes)
        if dependant is None or not required_permissions(dependant)
    ]


def assert_admin_routes_protected(routes: Sequence[BaseRoute]) -> None:
    """Raise ``RuntimeError`` naming every unprotected ``/api/v1/admin`` route (deny by default)."""
    missing = unprotected_admin_routes(routes)
    if missing:
        raise RuntimeError(
            "Every route under /api/v1/admin needs a require_permission(...) dependency "
            f"(permissions.md §4). Missing on: {'; '.join(missing)}"
        )
