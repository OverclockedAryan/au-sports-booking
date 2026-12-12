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
from typing import Any

import pytest
from pydantic import BaseModel, ValidationError

from app.core.settings_defaults import settings_defaults
from app.models.system_settings import SETTINGS_ID, SystemSettings
from app.schemas.me import MeProgram, MeResponse, MeSettings
from app.services.me import build_me_settings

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
    "permissions",
    "settings",
]
PROGRAM_KEYS = ["id", "name", "duration_years"]
SETTINGS_KEYS = [
    "opening_time",
    "closing_time",
    "slot_duration_mins",
    "block_granularity_mins",
    "quota_scope",
    "max_courts_per_day",
    "enable_self_cancellation",
    "self_cancel_cutoff_mins",
    "advance_booking_days",
    "no_show_after_mins",
    "default_daily_quota",
    "walk_in_cutoff_mins",
]
DEFAULT_SETTINGS_JSON = {
    "opening_time": "08:00",
    "closing_time": "20:00",
    "slot_duration_mins": 60,
    "block_granularity_mins": 15,
    "quota_scope": "per_sport",
    "max_courts_per_day": None,
    "enable_self_cancellation": True,
    "self_cancel_cutoff_mins": 30,
    "advance_booking_days": 0,
    "no_show_after_mins": 10,
    "default_daily_quota": 1,
    "walk_in_cutoff_mins": 15,
}

MODELS = [
    pytest.param(MeResponse, ME_KEYS, id="MeResponse"),
    pytest.param(MeProgram, PROGRAM_KEYS, id="MeProgram"),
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
        "program": {"id": 3, "name": "B.Tech", "duration_years": 4},
        "admission_year": 2024,
        "onboarding_complete": False,
        "permissions": [],
        "settings": DEFAULT_SETTINGS_JSON,
    }

    assert MeResponse.model_validate(example).model_dump(mode="json") == example


@pytest.mark.parametrize("nested", ["program", "settings"])
def test_nested_objects_refuse_extra_keys(nested: str) -> None:
    example: dict[str, Any] = {
        "id": "2b6f0c1e-7f1a-4c1e-9a43-1d2f3e4a5b6c",
        "email": "aarav.p@ahduni.edu.in",
        "full_name": None,
        "role": "view_only",
        "verification_status": "APPROVED",
        "verified_until": None,
        "program": {"id": 3, "name": "B.Tech", "duration_years": 4},
        "admission_year": None,
        "onboarding_complete": True,
        "permissions": ["view_bookings", "view_dashboard", "view_history"],
        "settings": {**DEFAULT_SETTINGS_JSON},
    }
    example[nested] = {**example[nested], "extra": 1}

    with pytest.raises(ValidationError):
        MeResponse.model_validate(example)


def test_the_response_never_carries_id_card_paths() -> None:
    every_key = ME_KEYS + PROGRAM_KEYS + SETTINGS_KEYS
    assert [key for key in every_key if "path" in key or "id_card" in key] == []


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
        MeProgram.model_validate({"id": 1, "name": "BTech", "duration_years": 4, "is_active": True})
