"""docs/03-architecture/role-permissions.json equals the backend role map and settings defaults.

The JSON is the shared contract for frontend parity (#28): the frontend tests ``can()`` against it
in #84. Here it is compared with ``ROLE_PERMISSIONS``, ``permissions_for`` under the default
``system_settings`` row, and the ``Permission`` constant in frontend/src/auth/permissions.ts
(parsed at test time, like the audit-action test).
"""

import json
import re
from functools import cache
from pathlib import Path
from typing import Any

import pytest

from app.auth.permissions import (
    ROLE_PERMISSIONS,
    Permission,
    effective_id_approver_roles,
    permissions_for,
)
from app.core.settings_defaults import SETTINGS_DEFAULTS, settings_defaults
from app.models.enums import Role
from app.models.system_settings import SystemSettings
from app.models.user import User

REPO_ROOT = Path(__file__).resolve().parents[3]
ROLE_PERMISSIONS_JSON = REPO_ROOT / "docs" / "03-architecture" / "role-permissions.json"


@cache
def _doc() -> dict[str, Any]:
    data: dict[str, Any] = json.loads(ROLE_PERMISSIONS_JSON.read_text(encoding="utf-8"))
    return data


def _as_sets(mapping: dict[str, list[str]]) -> dict[str, set[str]]:
    for values in mapping.values():
        assert len(values) == len(set(values)), "a permission is listed twice"
    return {key: set(values) for key, values in mapping.items()}


def _frontend_permission_constant() -> dict[str, str]:
    """``NAME -> 'wire_value'`` from ``export const Permission = { ... } as const``."""
    path = REPO_ROOT / _doc()["frontend"]["file"]
    constant = _doc()["frontend"]["constant"]
    content = path.read_text(encoding="utf-8")
    match = re.search(rf"export const {constant} = \{{(?P<body>.*?)\}} as const;", content, re.S)
    assert match is not None, f"{constant} not found in {path}"
    pairs = dict(re.findall(r"^\s*([A-Z][A-Z0-9_]*)\s*:\s*'([a-z_]+)'", match["body"], re.M))
    assert pairs, f"no entries parsed from {constant}"
    return pairs


def test_permissions_are_the_wire_values_in_order() -> None:
    assert _doc()["permissions"] == [permission.value for permission in Permission]


def test_role_permissions_equal_the_backend_map() -> None:
    assert _as_sets(_doc()["role_permissions"]) == {
        role.value: {permission.value for permission in granted}
        for role, granted in ROLE_PERMISSIONS.items()
    }


def test_id_approver_settings_match_the_backend() -> None:
    approvers = _doc()["id_approver_roles"]

    assert _doc()["id_approver_permission"] == Permission.REVIEW_IDS
    assert approvers["default"] == SETTINGS_DEFAULTS["id_approver_roles"]
    # super_admin counts even when the list is empty; only "allowed" roles can ever count.
    assert effective_id_approver_roles(SystemSettings(id_approver_roles=[])) == set(
        approvers["always"]
    )
    everything = [role.value for role in Role]
    assert effective_id_approver_roles(SystemSettings(id_approver_roles=everything)) == set(
        approvers["allowed"]
    )


@pytest.mark.parametrize("role", list(Role))
def test_effective_permissions_with_the_default_settings(role: Role) -> None:
    expected = _as_sets(_doc()["effective_permissions_with_default_id_approver_roles"])
    settings = SystemSettings(id=1, **settings_defaults())

    assert permissions_for(User(role=role), settings) == expected[role.value]


def test_effective_permissions_follow_from_the_role_map_and_default_approvers() -> None:
    doc = _doc()
    fixed = _as_sets(doc["role_permissions"])
    effective = _as_sets(doc["effective_permissions_with_default_id_approver_roles"])
    approvers = set(doc["id_approver_roles"]["default"])

    assert set(effective) == set(fixed) == {role.value for role in Role}
    for role, granted in fixed.items():
        extra = {doc["id_approver_permission"]} if role in approvers else set()
        assert effective[role] == granted | extra


def test_frontend_names_cover_every_permission() -> None:
    assert list(_doc()["frontend"]["names"]) == _doc()["permissions"]


def test_frontend_permission_constant_matches_the_mapping() -> None:
    expected = {name: value for value, name in _doc()["frontend"]["names"].items()}

    assert _frontend_permission_constant() == expected
