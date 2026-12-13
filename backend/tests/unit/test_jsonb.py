"""to_jsonb(): values stored in audit_logs.details and email_outbox.payload (#18)."""

import uuid
from collections.abc import Mapping
from datetime import UTC, date, datetime, time
from decimal import Decimal
from enum import Enum, IntEnum
from typing import Any

import pytest

from app.db.jsonb import to_jsonb, to_jsonb_object
from app.models.enums import AuditAction, Role

BLOCK_ID = uuid.UUID("6f1c2d3e-4b5a-4c6d-8e7f-90a1b2c3d4e5")


class _Weekday(IntEnum):
    MONDAY = 0


class _LegacyField(str, Enum):  # noqa: UP042 (the old-style mixin is what this test covers)
    OPENING_TIME = "opening_time"


@pytest.mark.parametrize("value", ["Practice", 4, 2.5, True, False, None])
def test_json_scalars_pass_through(value: object) -> None:
    result = to_jsonb(value)
    assert result == value
    assert type(result) is type(value)


def test_str_enum_becomes_a_plain_string() -> None:
    result = to_jsonb(Role.VIEW_ONLY)
    assert result == "view_only"
    assert type(result) is str


def test_int_enum_becomes_its_value() -> None:
    result = to_jsonb(_Weekday.MONDAY)
    assert result == 0
    assert type(result) is int


def test_date_and_time_become_iso_8601() -> None:
    assert to_jsonb(date(2026, 12, 14)) == "2026-12-14"
    assert to_jsonb(time(8, 0)) == "08:00:00"


def test_datetime_becomes_iso_8601_in_ist() -> None:
    assert to_jsonb(datetime(2026, 12, 12, 3, 0, tzinfo=UTC)) == "2026-12-12T08:30:00+05:30"


def test_naive_datetime_is_rejected() -> None:
    with pytest.raises(ValueError, match="Naive datetime"):
        to_jsonb(datetime(2026, 12, 12, 8, 30))  # noqa: DTZ001


def test_uuid_becomes_its_canonical_string() -> None:
    assert to_jsonb(BLOCK_ID) == "6f1c2d3e-4b5a-4c6d-8e7f-90a1b2c3d4e5"


def test_nested_values_are_converted() -> None:
    value = {
        "after": {
            "block_date": date(2026, 12, 14),
            "venue_ids": (1, 2),
            "recurrence_group_id": BLOCK_ID,
            "id_approver_roles": frozenset({Role.SUPER_ADMIN, Role.RECEPTION_ADMIN}),
        },
        "reason": "Practice",
    }

    assert to_jsonb(value) == {
        "after": {
            "block_date": "2026-12-14",
            "venue_ids": [1, 2],
            "recurrence_group_id": str(BLOCK_ID),
            "id_approver_roles": ["reception_admin", "super_admin"],
        },
        "reason": "Practice",
    }


def test_str_enum_keys_become_plain_strings() -> None:
    result = to_jsonb_object({AuditAction.ID_APPROVED: 1})
    assert result == {"ID_APPROVED": 1}
    assert all(type(key) is str for key in result)


def test_str_mixin_enum_keys_become_their_value() -> None:
    """``str()`` of a ``(str, Enum)`` member is ``"_LegacyField.OPENING_TIME"``; keep the value."""
    result = to_jsonb_object({_LegacyField.OPENING_TIME: "08:00"})
    assert result == {"opening_time": "08:00"}
    assert all(type(key) is str for key in result)
    assert to_jsonb({"after": {_LegacyField.OPENING_TIME: _LegacyField.OPENING_TIME}}) == {
        "after": {"opening_time": "opening_time"}
    }


def test_non_string_keys_are_rejected() -> None:
    mapping: Mapping[Any, object] = {1: "Court 1"}
    with pytest.raises(TypeError, match="keys must be strings"):
        to_jsonb_object(mapping)
    with pytest.raises(TypeError, match="keys must be strings"):
        to_jsonb({"after": mapping})


def test_unsupported_type_is_rejected_without_echoing_the_value() -> None:
    with pytest.raises(TypeError, match="Decimal") as excinfo:
        to_jsonb({"amount": Decimal("12.34")})
    assert "12.34" not in str(excinfo.value)


@pytest.mark.parametrize("value", [float("nan"), float("inf")])
def test_non_finite_floats_are_rejected(value: float) -> None:
    with pytest.raises(ValueError, match="NaN or infinity"):
        to_jsonb(value)


@pytest.mark.parametrize(
    "value",
    [
        "a\x00b",
        "\x00",
        ["ok", "bad\x00"],
        {"reason": "WSP\x00"},
        {"nested": {"list": [{"x": "\x00"}]}},
    ],
)
def test_nul_characters_are_rejected_without_echoing_the_value(value: object) -> None:
    # PostgreSQL text and JSONB cannot hold U+0000 (asyncpg fails at flush with SQLSTATE 22P05,
    # leaving the session unusable), so it is refused before anything reaches the session.
    with pytest.raises(ValueError, match="NUL") as excinfo:
        to_jsonb(value)
    assert "WSP" not in str(excinfo.value)


def test_a_nul_character_in_a_key_is_rejected() -> None:
    with pytest.raises(ValueError, match="NUL"):
        to_jsonb_object({"rea\x00son": "WSP"})
