"""User ID card helpers without a database: has_id_card, onboarding_complete, CHECK (#19)."""

from typing import Any

import pytest
from sqlalchemy import CheckConstraint

from app.core.time import now_utc
from app.db.base import Base
from app.models import User
from app.models.enums import STAFF_ROLES, Role
from app.storage.id_cards import ID_CARD_PATH_PATTERN, new_relative_path

ONBOARDING_FIELDS = [
    "program_id",
    "admission_year",
    "id_card_consent_at",
    "id_card_front_path",
    "id_card_back_path",
]


def _onboarded(**overrides: Any) -> dict[str, Any]:
    fields: dict[str, Any] = {
        "program_id": 1,
        "admission_year": 2024,
        "id_card_consent_at": now_utc(),
        "id_card_front_path": new_relative_path(),
        "id_card_back_path": new_relative_path(),
        "id_card_uploaded_at": now_utc(),
    }
    fields.update(overrides)
    return fields


def test_student_with_all_five_fields_has_completed_onboarding() -> None:
    user = User(email="aarav@ahduni.edu.in", role=Role.STUDENT, **_onboarded())

    assert user.has_id_card is True
    assert user.onboarding_complete is True


def test_student_without_the_upload_time_has_still_completed_onboarding() -> None:
    user = User(email="aarav@ahduni.edu.in", **_onboarded(id_card_uploaded_at=None))

    assert user.onboarding_complete is True


@pytest.mark.parametrize("missing", ONBOARDING_FIELDS)
def test_student_missing_one_field_has_not_completed_onboarding(missing: str) -> None:
    user = User(email="aarav@ahduni.edu.in", role=Role.STUDENT, **_onboarded(**{missing: None}))

    assert user.onboarding_complete is False


def test_new_student_has_not_completed_onboarding() -> None:
    user = User(email="aarav@ahduni.edu.in")

    assert user.has_id_card is False
    assert user.onboarding_complete is False


@pytest.mark.parametrize("role", sorted(STAFF_ROLES))
def test_staff_have_always_completed_onboarding(role: Role) -> None:
    user = User(email="sonia.mehta@ahduni.edu.in", role=role)

    assert user.has_id_card is False
    assert user.onboarding_complete is True


@pytest.mark.parametrize(
    ("front", "back", "expected"),
    [(True, True, True), (True, False, False), (False, True, False), (False, False, False)],
)
def test_has_id_card_needs_both_paths(front: bool, back: bool, expected: bool) -> None:
    user = User(
        email="aarav@ahduni.edu.in",
        id_card_front_path=new_relative_path() if front else None,
        id_card_back_path=new_relative_path() if back else None,
    )

    assert user.has_id_card is expected


def test_path_format_check_uses_the_storage_pattern() -> None:
    """The model CHECK and app.storage.id_cards validate paths with the same regex."""
    checks = {
        str(constraint.name): str(constraint.sqltext)
        for constraint in Base.metadata.tables["users"].constraints
        if isinstance(constraint, CheckConstraint)
    }

    sqltext = checks["ck_users_id_card_path_format"]
    assert sqltext.count(f"~ '{ID_CARD_PATH_PATTERN}'") == 2
    assert "id_card_front_path" in sqltext
    assert "id_card_back_path" in sqltext
    assert "ck_users_id_card_paths_together" in checks
    assert "ck_users_id_card_requires_consent" in checks
