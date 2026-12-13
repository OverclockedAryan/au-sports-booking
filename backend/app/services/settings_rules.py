"""Validation of ``system_settings`` values shared by every writer of the row (#45).

No route calls this yet: ``PATCH /admin/settings`` (#69) will validate each changed value here
before it saves the row, and anything else that writes a setting must do the same. The
``system_settings`` CHECK constraints are the backstop; a value that reaches one is a bug
(``500``), so the rules here must be at least as strict as the CHECKs. Plain functions: no
database access, no commit.
"""

from typing import Final

from app.core.errors import ApiError, ErrorCode
from app.models.enums import Role

__all__ = [
    "ID_APPROVER_ROLE_CHOICES",
    "INVALID_ID_APPROVER_ROLES_MESSAGE",
    "validate_id_approver_roles",
]

ID_APPROVER_ROLE_CHOICES: Final = (Role.SUPER_ADMIN.value, Role.RECEPTION_ADMIN.value)
"""The only values ``id_approver_roles`` may hold, in the order they are stored (permissions.md
§3). ``super_admin`` is required; ``view_only`` and ``student`` can never approve IDs."""

INVALID_ID_APPROVER_ROLES_MESSAGE: Final = (
    "ID approvers must include Super admin and may add Reception admin."
)


def validate_id_approver_roles(value: object) -> list[str]:
    """Return ``value`` as the list to store in ``system_settings.id_approver_roles``.

    Valid: a list or tuple of distinct strings, each ``super_admin`` or ``reception_admin``, that
    includes ``super_admin`` (so ID checks can never be left without an approver). Anything else
    is rejected with ``400 INVALID_SETTINGS``: an empty list, a repeated role, another role, a
    different spelling, and any value that is not a list or tuple. The same rule backs the
    database as ``ck_system_settings_id_approver_roles_valid``.

    The result is in ``ID_APPROVER_ROLE_CHOICES`` order (``super_admin`` first), whatever order the
    caller sent, so the same choice is always stored (and audited) the same way.
    """
    if not isinstance(value, list | tuple):
        raise _invalid()
    roles: list[object] = list(value)
    if (
        not all(isinstance(role, str) for role in roles)
        or len(set(roles)) != len(roles)
        or not set(roles) <= set(ID_APPROVER_ROLE_CHOICES)
        or Role.SUPER_ADMIN.value not in roles
    ):
        raise _invalid()
    return [role for role in ID_APPROVER_ROLE_CHOICES if role in roles]


def _invalid() -> ApiError:
    return ApiError(400, ErrorCode.INVALID_SETTINGS, INVALID_ID_APPROVER_ROLES_MESSAGE)
