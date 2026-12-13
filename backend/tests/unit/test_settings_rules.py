"""Booking rules validation without a database (``app.services.settings_rules``; #69).

Expectations follow issue #69's validation table and api-design.md ``PATCH /admin/settings``; the
id_approver_roles validator itself is covered in tests/authz/test_id_approver_roles.py (#45). The
API behaviour is in tests/integration/test_admin_settings_api.py.
"""

import re
from collections.abc import Mapping
from datetime import date, time

import pytest
from sqlalchemy import CheckConstraint

from app.core.errors import ApiError, ErrorCode
from app.core.settings_defaults import SETTINGS_DEFAULTS, settings_defaults
from app.db.base import Base
from app.models.enums import QuotaScope
from app.services.admin_settings import (
    NO_SHOW_AFTER_GAMES_END_WARNING,
    bookings_keep_times_warning,
    no_show_after_games_end_warning,
    short_final_slot_no_show_warning,
)
from app.services.settings_rules import (
    EDITABLE_SETTINGS,
    HOURS_ORDER_MESSAGE,
    INT_RULES,
    READ_ONLY_FIELD_MESSAGE,
    SETTING_MESSAGES,
    UNKNOWN_FIELD_MESSAGE,
    ParsedPatch,
    invalid_settings,
    minutes_open,
    parse_settings_patch,
    settings_errors,
    slot_longer_than_hours_message,
    validate_patch,
    walk_in_not_shorter_message,
)

# The issue's table (proposed limits marked † there), written out by hand, not read from code.
INT_LIMITS = {
    "slot_duration_mins": (15, 240),
    "max_block_series_days": (1, 366),
    "default_daily_quota": (1, 20),
    "max_courts_per_day": (1, 20),
    "walk_in_cutoff_mins": (0, 120),
    "self_cancel_cutoff_mins": (0, 1440),
    "advance_booking_days": (0, 30),
    "no_show_after_mins": (0, 240),
    "verification_validity_months": (1, 60),
    "expiry_reminder_days": (1, 180),
}
BLOCK_STEPS = {5, 10, 15, 20, 30, 60}


def _errors(**changes: object) -> dict[str, str]:
    """``settings_errors`` for the defaults with ``changes`` applied (as stored values)."""
    return settings_errors(settings_defaults() | changes)


# --- The tables ------------------------------------------------------------------------------


def test_every_documented_setting_is_editable_and_has_a_sentence() -> None:
    assert tuple(SETTINGS_DEFAULTS) == EDITABLE_SETTINGS
    assert set(SETTING_MESSAGES) == set(EDITABLE_SETTINGS)
    assert all(message.endswith(".") for message in SETTING_MESSAGES.values())
    # No academic-year-end settings any more (ADR-012).
    assert not any(key.startswith("academic_year_end") for key in EDITABLE_SETTINGS)


def test_the_documented_defaults_are_valid() -> None:
    assert settings_errors(settings_defaults()) == {}


@pytest.mark.parametrize(("key", "limits"), sorted(INT_LIMITS.items()))
def test_number_limits_match_the_issue_table(key: str, limits: tuple[int, int]) -> None:
    low, high = limits
    rule = INT_RULES[key]
    assert (rule.low, rule.high) == (low, high)
    assert rule.allows(low)
    assert rule.allows(high)
    assert not rule.allows(low - 1)
    assert not rule.allows(high + 1)


def test_block_granularity_is_one_of_the_listed_steps() -> None:
    rule = INT_RULES["block_granularity_mins"]
    allowed = {step for step in range(0, 121) if rule.allows(step)}
    assert allowed == BLOCK_STEPS


def test_only_max_courts_per_day_may_be_null() -> None:
    assert {key for key, rule in INT_RULES.items() if rule.nullable} == {"max_courts_per_day"}
    assert _errors(max_courts_per_day=None) == {}
    assert set(_errors(verification_validity_months=None)) == {"verification_validity_months"}


def test_numbers_are_whole_numbers_never_booleans_or_floats() -> None:
    rule = INT_RULES["default_daily_quota"]
    assert rule.allows(1)
    assert not rule.allows(True)
    assert not rule.allows(1.0)
    assert not rule.allows("1")


def test_every_rule_is_at_least_as_strict_as_the_database_checks() -> None:
    """A value the API accepts never reaches a CHECK (which would be a 500)."""
    checks = " ".join(
        str(constraint.sqltext)
        for constraint in Base.metadata.tables["system_settings"].constraints
        if isinstance(constraint, CheckConstraint)
    )
    for key in ("slot_duration_mins", "block_granularity_mins", "max_block_series_days"):
        assert f"{key} > 0" in checks
        assert INT_RULES[key].low > 0
    for key in (
        "walk_in_cutoff_mins",
        "self_cancel_cutoff_mins",
        "advance_booking_days",
        "no_show_after_mins",
        "expiry_reminder_days",
    ):
        assert f"{key} >= 0" in checks
        assert INT_RULES[key].low >= 0
    assert "default_daily_quota >= 1" in checks
    assert INT_RULES["default_daily_quota"].low >= 1
    assert "max_courts_per_day >= 1" in checks
    assert INT_RULES["max_courts_per_day"].low >= 1
    low, high = _validity_check_bounds(checks)
    assert INT_RULES["verification_validity_months"].low >= low
    assert INT_RULES["verification_validity_months"].high <= high


def _validity_check_bounds(checks: str) -> tuple[int, int]:
    """The bounds of ``ck_system_settings_validity_months_range`` (1..60 since #148, ADR-012)."""
    found = re.search(r"verification_validity_months BETWEEN (\d+) AND (\d+)", checks)
    assert found, "the verification_validity_months CHECK is no longer a BETWEEN range"
    return int(found[1]), int(found[2])


# --- settings_errors: one rule per setting -------------------------------------------------


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("slot_duration_mins", 20),
        ("slot_duration_mins", 45),
        ("slot_duration_mins", 240),
        ("block_granularity_mins", 20),
        ("max_block_series_days", 366),
        ("quota_scope", QuotaScope.PER_COURT),
        ("default_daily_quota", 20),
        ("max_courts_per_day", 1),
        ("walk_in_cutoff_mins", 0),
        ("walk_in_cutoff_mins", 59),
        ("enable_self_cancellation", False),
        ("self_cancel_cutoff_mins", 1440),
        ("advance_booking_days", 30),
        ("no_show_after_mins", 240),
        ("id_approver_roles", ["super_admin"]),
        ("verification_validity_months", 60),
        ("expiry_reminder_days", 180),
    ],
)
def test_a_valid_value_passes(key: str, value: object) -> None:
    assert _errors(**{key: value}) == {}


@pytest.mark.parametrize(
    ("key", "value"),
    [
        ("slot_duration_mins", 62),
        ("slot_duration_mins", 0),
        ("block_granularity_mins", 25),
        ("max_block_series_days", 0),
        ("quota_scope", "per_day"),
        ("default_daily_quota", 0),
        ("max_courts_per_day", 21),
        ("walk_in_cutoff_mins", -1),
        ("enable_self_cancellation", 1),
        ("self_cancel_cutoff_mins", -1),
        ("advance_booking_days", 31),
        ("no_show_after_mins", -1),
        ("id_approver_roles", ["reception_admin"]),
        ("verification_validity_months", 0),
        ("expiry_reminder_days", 0),
        ("opening_time", "08:00"),
    ],
)
def test_a_bad_value_is_reported_with_its_sentence(key: str, value: object) -> None:
    assert _errors(**{key: value}) == {key: SETTING_MESSAGES[key]}


def test_opening_must_be_before_closing() -> None:
    expected = {"opening_time": HOURS_ORDER_MESSAGE, "closing_time": HOURS_ORDER_MESSAGE}
    assert _errors(opening_time=time(20, 0)) == expected
    assert _errors(opening_time=time(21, 0)) == expected
    assert _errors(opening_time=time(19, 0)) == {}


def test_one_booking_must_fit_in_the_opening_hours() -> None:
    assert _errors(closing_time=time(9, 0)) == {}
    assert _errors(closing_time=time(8, 59)) == {
        "slot_duration_mins": slot_longer_than_hours_message(59)
    }
    assert slot_longer_than_hours_message(59) == (
        "A booking can't last longer than the courts are open (59 minutes)."
    )


def test_hours_need_not_divide_by_the_slot_length() -> None:
    """08:10-20:00 with 60-minute slots: a short final slot, not an error (Rule 1)."""
    assert _errors(opening_time=time(8, 10)) == {}
    assert _errors(opening_time=time(8, 10), slot_duration_mins=45) == {}


def test_the_shortest_booking_needs_a_shorter_late_booking_cutoff() -> None:
    assert _errors(slot_duration_mins=15, walk_in_cutoff_mins=14) == {}


def test_the_late_booking_cutoff_must_be_shorter_than_a_booking() -> None:
    assert _errors(slot_duration_mins=15) == {
        "walk_in_cutoff_mins": walk_in_not_shorter_message(15)
    }
    assert _errors(slot_duration_mins=30, walk_in_cutoff_mins=30) == {
        "walk_in_cutoff_mins": walk_in_not_shorter_message(30)
    }
    assert _errors(slot_duration_mins=30, walk_in_cutoff_mins=29) == {}


def test_settings_errors_needs_every_setting() -> None:
    values = settings_defaults()
    del values["expiry_reminder_days"]
    with pytest.raises(KeyError, match="expiry_reminder_days"):
        settings_errors(values)


def test_minutes_open() -> None:
    assert minutes_open(time(8, 0), time(20, 0)) == 720
    assert minutes_open(time(8, 10), time(20, 0)) == 710
    assert minutes_open(time(20, 0), time(8, 0)) == -720


# --- parse_settings_patch: types and unknown fields ----------------------------------------


def test_parse_converts_json_values_to_stored_types() -> None:
    parsed = parse_settings_patch(
        {
            "opening_time": "08:30",
            "closing_time": "23:59",
            "quota_scope": "per_court",
            "enable_self_cancellation": False,
            "id_approver_roles": ["reception_admin", "super_admin"],
            "max_courts_per_day": None,
            "advance_booking_days": 3,
        }
    )

    assert parsed == ParsedPatch(
        values={
            "opening_time": time(8, 30),
            "closing_time": time(23, 59),
            "quota_scope": QuotaScope.PER_COURT,
            "enable_self_cancellation": False,
            "id_approver_roles": ["super_admin", "reception_admin"],
            "max_courts_per_day": None,
            "advance_booking_days": 3,
        },
        errors={},
    )
    assert parse_settings_patch({}) == ParsedPatch(values={}, errors={})


@pytest.mark.parametrize(
    ("key", "raw"),
    [
        ("opening_time", "8:00"),
        ("opening_time", "08:00:00"),
        ("opening_time", "24:00"),
        ("opening_time", "08:60"),
        ("opening_time", 800),
        ("opening_time", None),
        ("closing_time", " 20:00"),
        ("slot_duration_mins", "60"),
        ("slot_duration_mins", 60.0),
        ("slot_duration_mins", True),
        ("slot_duration_mins", None),
        ("max_courts_per_day", "2"),
        ("max_courts_per_day", False),
        ("quota_scope", "PER_SPORT"),
        ("quota_scope", None),
        ("enable_self_cancellation", "true"),
        ("enable_self_cancellation", 0),
        ("enable_self_cancellation", None),
        ("id_approver_roles", "super_admin"),
        ("id_approver_roles", ["super_admin", "super_admin"]),
        ("id_approver_roles", None),
        ("verification_validity_months", None),
        ("expiry_reminder_days", [30]),
    ],
)
def test_parse_refuses_a_badly_typed_value(key: str, raw: object) -> None:
    parsed = parse_settings_patch({key: raw, "advance_booking_days": 2})

    assert parsed.errors == {key: SETTING_MESSAGES[key]}
    assert parsed.values == {"advance_booking_days": 2}


def test_parse_collects_read_only_unknown_and_typing_problems_without_raising() -> None:
    parsed = parse_settings_patch(
        {
            "opening_time": "09:00",
            "updated_at": "2026-12-11T15:55:00+05:30",
            "updated_by": None,
            "updated_by_name": "Sonia Mehta",
            "id": 2,
            "academic_year_end_month": 5,
            "slot_duration_mins": "60",
        }
    )

    assert parsed.errors == {
        "updated_at": READ_ONLY_FIELD_MESSAGE,
        "updated_by": READ_ONLY_FIELD_MESSAGE,
        "updated_by_name": READ_ONLY_FIELD_MESSAGE,
        "id": READ_ONLY_FIELD_MESSAGE,
        "academic_year_end_month": UNKNOWN_FIELD_MESSAGE,
        "slot_duration_mins": SETTING_MESSAGES["slot_duration_mins"],
    }
    assert parsed.values == {"opening_time": time(9, 0)}


def test_an_unknown_key_that_is_not_valid_unicode_is_named_so_it_can_be_sent_back() -> None:
    # JSON allows "\ud800" (a lone surrogate); echoed as is, the 400 body cannot be encoded.
    parsed = parse_settings_patch({"bad\ud800key": 1, "\udfff": 2, "caf\u00e9": 3})

    assert parsed.errors == {
        "bad\ufffdkey": UNKNOWN_FIELD_MESSAGE,
        "\ufffd": UNKNOWN_FIELD_MESSAGE,
        "caf\u00e9": UNKNOWN_FIELD_MESSAGE,
    }
    "".join(parsed.errors).encode("utf-8")  # never raises UnicodeEncodeError


# --- validate_patch: every problem in one 400 -------------------------------------------------


def _validate(body: dict[str, object]) -> Mapping[str, str] | None:
    """``field_errors`` of ``validate_patch`` for ``body`` on top of the defaults, or ``None``."""
    parsed = parse_settings_patch(body)
    try:
        validate_patch(parsed, settings_defaults() | parsed.values)
    except ApiError as exc:
        assert (exc.status_code, exc.error_code) == (400, ErrorCode.INVALID_SETTINGS)
        assert exc.details is not None
        field_errors: Mapping[str, str] = exc.details["field_errors"]
        assert exc.message == " ".join(dict.fromkeys(field_errors.values()))
        return field_errors
    return None


def test_type_errors_unknown_fields_and_range_errors_come_back_together() -> None:
    assert _validate(
        {
            "opening_time": "8am",
            "capacity": 4,
            "slot_duration_mins": 7,
            "advance_booking_days": 99,
            "walk_in_cutoff_mins": 15,
        }
    ) == {
        "opening_time": SETTING_MESSAGES["opening_time"],
        "capacity": UNKNOWN_FIELD_MESSAGE,
        "slot_duration_mins": SETTING_MESSAGES["slot_duration_mins"],
        "advance_booking_days": SETTING_MESSAGES["advance_booking_days"],
    }


def test_a_rule_between_settings_is_skipped_when_one_side_did_not_parse() -> None:
    """It would compare with the stored value, not with what was sent."""
    # The cutoff (within 0-120) is not compared with a slot length that did not parse...
    assert _validate({"slot_duration_mins": "30", "walk_in_cutoff_mins": 90}) == {
        "slot_duration_mins": SETTING_MESSAGES["slot_duration_mins"]
    }
    # ...nor closing with an opening time that did not parse...
    assert _validate({"opening_time": "8am", "closing_time": "07:00"}) == {
        "opening_time": SETTING_MESSAGES["opening_time"]
    }
    # ...but both are checked when they parsed.
    assert _validate({"slot_duration_mins": 30, "walk_in_cutoff_mins": 90}) == {
        "walk_in_cutoff_mins": walk_in_not_shorter_message(30)
    }
    assert _validate({"opening_time": "08:00", "closing_time": "07:00"}) == {
        "opening_time": HOURS_ORDER_MESSAGE,
        "closing_time": HOURS_ORDER_MESSAGE,
    }


def test_a_valid_patch_passes() -> None:
    assert _validate({}) is None
    assert _validate({"opening_time": "08:10", "advance_booking_days": 30}) is None


def test_settings_errors_skips_the_named_settings() -> None:
    values = settings_defaults() | {"slot_duration_mins": 7, "advance_booking_days": 99}

    assert set(settings_errors(values)) == {"slot_duration_mins", "advance_booking_days"}
    assert settings_errors(values, skip={"slot_duration_mins"}) == {
        "advance_booking_days": SETTING_MESSAGES["advance_booking_days"]
    }


def test_invalid_settings_builds_the_documented_envelope() -> None:
    error = invalid_settings({"a": "One.", "b": "Two.", "c": "One."})

    assert (error.status_code, error.error_code) == (400, ErrorCode.INVALID_SETTINGS)
    assert error.message == "One. Two."
    assert error.details == {"field_errors": {"a": "One.", "b": "Two.", "c": "One."}}


# --- Warning wording -------------------------------------------------------------------------

TODAY = date(2026, 12, 14)


def test_bookings_keep_times_warning_wording() -> None:
    assert bookings_keep_times_warning({}, TODAY) is None
    assert bookings_keep_times_warning({TODAY: 1}, TODAY) == (
        "1 booking later today keeps its original times."
    )
    assert bookings_keep_times_warning({TODAY: 12}, TODAY) == (
        "12 bookings later today keep their original times."
    )
    assert bookings_keep_times_warning({TODAY: 2, date(2026, 12, 15): 1}, TODAY) == (
        "3 upcoming bookings keep their original times."
    )
    assert bookings_keep_times_warning({date(2026, 12, 16): 1}, TODAY) == (
        "1 upcoming booking keeps its original times."
    )


def _no_show_warning(**changes: object) -> str | None:
    return no_show_after_games_end_warning(settings_defaults() | changes, TODAY)


def test_no_show_warning_compares_with_the_slot_length() -> None:
    assert _no_show_warning(no_show_after_mins=59) is None
    assert _no_show_warning(no_show_after_mins=60) == NO_SHOW_AFTER_GAMES_END_WARNING
    assert _no_show_warning(no_show_after_mins=90) == NO_SHOW_AFTER_GAMES_END_WARNING


def test_no_show_warning_compares_with_a_short_final_slot() -> None:
    """08:10-20:00 with 60-minute slots ends with a 50-minute game (Rule 1)."""
    assert _no_show_warning(opening_time=time(8, 10), no_show_after_mins=49) is None
    assert _no_show_warning(opening_time=time(8, 10), no_show_after_mins=50) == (
        short_final_slot_no_show_warning(50)
    )
    assert short_final_slot_no_show_warning(50) == (
        "With these values, no-shows for the shorter last game of the day (50 minutes) "
        "can only be marked after it ends."
    )
    # A leftover shorter than the late booking cutoff is not offered, so it does not count.
    assert (
        _no_show_warning(closing_time=time(20, 10), no_show_after_mins=10, walk_in_cutoff_mins=15)
        is None
    )
    assert _no_show_warning(
        closing_time=time(20, 10), no_show_after_mins=10, walk_in_cutoff_mins=10
    ) == short_final_slot_no_show_warning(10)


def test_one_minute_is_singular_in_every_sentence() -> None:
    # 08:00-08:01 is open for one minute; 08:00-20:01 with no cutoff ends with a 1-minute game.
    assert slot_longer_than_hours_message(1) == (
        "A booking can't last longer than the courts are open (1 minute)."
    )
    assert short_final_slot_no_show_warning(1) == (
        "With these values, no-shows for the shorter last game of the day (1 minute) "
        "can only be marked after it ends."
    )
    assert _no_show_warning(
        closing_time=time(20, 1), no_show_after_mins=10, walk_in_cutoff_mins=0
    ) == short_final_slot_no_show_warning(1)
