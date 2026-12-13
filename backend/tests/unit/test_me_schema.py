"""The GET /me response model and its settings mapping, without a database (#26).

The key lists below are written by hand on purpose, and the ```json example under ``GET /me`` in
docs/03-architecture/api-design.md is parsed and checked against the models: adding, removing or
renaming a key fails here until the model, that example and these lists agree. The frontend
``Me`` type (frontend/src/lib/api/types.ts) is not checked here; change it in the same PR.
"""

import json
import re
from datetime import time
from pathlib import Path
from typing import Any, cast
from uuid import uuid4

import pytest
from pydantic import BaseModel, ValidationError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.settings_defaults import settings_defaults
from app.models.enums import Role, VerificationStatus
from app.models.system_settings import SETTINGS_ID, SystemSettings
from app.models.user import User
from app.schemas.me import MeProgram, MeRejection, MeResponse, MeSettings
from app.services.me import build_me_response, build_me_settings

ME_KEYS = [
    "id",
    "email",
    "full_name",
    "role",
    "verification_status",
    "verified_until",
    "program",
    "admission_year",
    "onboarding_complete",
    "id_card_uploaded_at",
    "rejection",
    "permissions",
    "settings",
]
PROGRAM_KEYS = ["id", "name"]
REJECTION_KEYS = ["reason_code", "message", "rejected_at"]
SETTINGS_KEYS = [
    "opening_time",
    "closing_time",
    "slot_duration_mins",
    "block_granularity_mins",
    "max_block_series_days",
    "quota_scope",
    "max_courts_per_day",
    "enable_self_cancellation",
    "self_cancel_cutoff_mins",
    "advance_booking_days",
    "no_show_after_mins",
    "default_daily_quota",
    "walk_in_cutoff_mins",
    "verification_validity_months",
]
DEFAULT_SETTINGS_JSON = {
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

MODELS = [
    pytest.param(MeResponse, ME_KEYS, id="MeResponse"),
    pytest.param(MeProgram, PROGRAM_KEYS, id="MeProgram"),
    pytest.param(MeRejection, REJECTION_KEYS, id="MeRejection"),
    pytest.param(MeSettings, SETTINGS_KEYS, id="MeSettings"),
]


@pytest.mark.parametrize(("model", "keys"), MODELS)
def test_keys_are_exactly_the_documented_ones(model: type[BaseModel], keys: list[str]) -> None:
    assert list(model.model_fields) == keys


@pytest.mark.parametrize(("model", "keys"), MODELS)
def test_every_key_is_always_present(model: type[BaseModel], keys: list[str]) -> None:
    # No defaults, so no key can be left out; "not applicable" is an explicit null.
    assert [name for name, field in model.model_fields.items() if not field.is_required()] == []
    schema = model.model_json_schema(mode="serialization")
    assert sorted(schema["required"]) == sorted(keys)


# --- The api-design.md example --------------------------------------------------------------

API_DESIGN_DOC = Path(__file__).resolve().parents[3] / "docs" / "03-architecture" / "api-design.md"
# The ```json block that follows the "- `GET /me` —" entry, before the next entry starts.
_ME_EXAMPLE = re.compile(r"^- `GET /me` —[^\n]*\n\s*```json\n(?P<json>.*?)\n\s*```", re.M | re.S)


def _documented_me_example() -> dict[str, Any]:
    content = API_DESIGN_DOC.read_text(encoding="utf-8")
    match = _ME_EXAMPLE.search(content)
    assert match, "No ```json example right under the `GET /me` entry in api-design.md"
    example: dict[str, Any] = json.loads(match["json"])
    return example


def test_the_api_design_example_has_the_model_keys() -> None:
    example = _documented_me_example()

    assert list(example) == list(MeResponse.model_fields)
    assert list(example["program"]) == list(MeProgram.model_fields)
    assert list(example["settings"]) == list(MeSettings.model_fields)


def test_the_api_design_example_is_a_valid_response() -> None:
    example = _documented_me_example()

    assert MeResponse.model_validate(example).model_dump(mode="json") == example


def test_a_full_body_round_trips_unchanged() -> None:
    # The nested objects are the pinned models too: a body with any other key fails to validate.
    example: dict[str, Any] = {
        "id": "2b6f0c1e-7f1a-4c1e-9a43-1d2f3e4a5b6c",
        "email": "aarav.p@ahduni.edu.in",
        "full_name": "Aarav Patel",
        "role": "student",
        "verification_status": "PENDING",
        "verified_until": None,
        "program": {"id": 3, "name": "B.Tech"},
        "admission_year": 2024,
        "onboarding_complete": False,
        "id_card_uploaded_at": "2026-12-11T10:42:00+05:30",
        "rejection": {
            "reason_code": "PHOTO_UNCLEAR",
            "message": "Your photo is blurry.",
            "rejected_at": "2026-12-11T15:02:00+05:30",
        },
        "permissions": [],
        "settings": DEFAULT_SETTINGS_JSON,
    }

    assert MeResponse.model_validate(example).model_dump(mode="json") == example


@pytest.mark.parametrize("nested", ["program", "settings", "rejection"])
def test_nested_objects_refuse_extra_keys(nested: str) -> None:
    example: dict[str, Any] = {
        "id": "2b6f0c1e-7f1a-4c1e-9a43-1d2f3e4a5b6c",
        "email": "aarav.p@ahduni.edu.in",
        "full_name": None,
        "role": "view_only",
        "verification_status": "APPROVED",
        "verified_until": None,
        "program": {"id": 3, "name": "B.Tech"},
        "admission_year": None,
        "onboarding_complete": True,
        "id_card_uploaded_at": None,
        "rejection": None,
        "permissions": ["view_bookings", "view_dashboard", "view_history"],
        "settings": {**DEFAULT_SETTINGS_JSON},
    }
    example["rejection"] = {
        "reason_code": "OTHER",
        "message": "Please resend.",
        "rejected_at": None,
    }
    example[nested] = {**example[nested], "extra": 1}

    with pytest.raises(ValidationError):
        MeResponse.model_validate(example)


def test_the_response_never_carries_id_card_paths() -> None:
    every_key = ME_KEYS + PROGRAM_KEYS + REJECTION_KEYS + SETTINGS_KEYS
    # id_card_uploaded_at is a timestamp, not a path.
    assert [key for key in every_key if "path" in key] == []


def test_settings_are_the_documented_values_with_hh_mm_times() -> None:
    settings = SystemSettings(id=SETTINGS_ID, **settings_defaults())

    assert build_me_settings(settings).model_dump(mode="json") == DEFAULT_SETTINGS_JSON


def test_times_drop_seconds_and_keep_leading_zeros() -> None:
    values: dict[str, Any] = settings_defaults()
    values.update(opening_time=time(7, 5, 59), closing_time=time(21, 30))
    settings = SystemSettings(id=SETTINGS_ID, **values)

    dumped = build_me_settings(settings).model_dump(mode="json")

    assert (dumped["opening_time"], dumped["closing_time"]) == ("07:05", "21:30")


@pytest.mark.parametrize("value", ["8:00", "24:00", "08:60", "08:00:00", ""])
def test_settings_refuse_a_time_that_is_not_hh_mm(value: str) -> None:
    fields = {**DEFAULT_SETTINGS_JSON, "opening_time": value}

    with pytest.raises(ValidationError):
        MeSettings.model_validate(fields)


def test_unknown_fields_are_refused() -> None:
    with pytest.raises(ValidationError):
        MeProgram.model_validate({"id": 1, "name": "BTech", "is_active": True})


async def test_reception_admin_me_response_includes_block_courts() -> None:
    user = User(
        id=uuid4(),
        email="reception@ahduni.edu.in",
        full_name="Ravi Shah",
        role=Role.RECEPTION_ADMIN,
        verification_status=VerificationStatus.APPROVED,
    )
    default_settings = SystemSettings(id=SETTINGS_ID, **settings_defaults())
    no_reception_approver = SystemSettings(
        id=SETTINGS_ID, **{**settings_defaults(), "id_approver_roles": ["super_admin"]}
    )
    session = cast(AsyncSession, object())

    with_default = await build_me_response(user, default_settings, session)
    without_review_ids = await build_me_response(user, no_reception_approver, session)

    assert with_default.settings.max_block_series_days == 183
    assert without_review_ids.settings.max_block_series_days == 183
    assert "block_courts" in with_default.permissions
    assert with_default.permissions == [
        "block_courts",
        "manage_bookings",
        "review_ids",
        "view_bookings",
        "view_dashboard",
        "view_history",
    ]
    assert without_review_ids.permissions == [
        "block_courts",
        "manage_bookings",
        "view_bookings",
        "view_dashboard",
        "view_history",
    ]


def test_build_me_settings_carries_custom_max_block_series_days() -> None:
    settings = SystemSettings(
        id=SETTINGS_ID, **{**settings_defaults(), "max_block_series_days": 90}
    )

    assert build_me_settings(settings).max_block_series_days == 90


@pytest.mark.parametrize("months", [1, 6, 12, 60])
def test_build_me_settings_carries_the_configured_renewal_period(months: int) -> None:
    """Student copy ("renew every N months") follows Booking rules (#148, PR #185 decision 1)."""
    settings = SystemSettings(
        id=SETTINGS_ID, **{**settings_defaults(), "verification_validity_months": months}
    )

    assert build_me_settings(settings).verification_validity_months == months


def test_the_renewal_period_is_a_non_null_integer() -> None:
    schema = MeSettings.model_json_schema(mode="serialization")
    assert schema["properties"]["verification_validity_months"]["type"] == "integer"
    with pytest.raises(ValidationError):
        MeSettings.model_validate({**DEFAULT_SETTINGS_JSON, "verification_validity_months": None})
