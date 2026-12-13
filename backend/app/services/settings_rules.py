"""Validation of ``system_settings`` values shared by every writer of the row (#45, #69).

The Booking rules API (``PATCH /admin/settings``, #69) parses the request with
``parse_settings_patch()``, merges what parsed into the stored values and checks the merged result
with ``validate_patch()`` / ``settings_errors()`` before it saves the row, reporting every problem
in one response; anything else that writes a setting does the same.
The ``system_settings`` CHECK constraints are the backstop; a value that reaches one is a bug
(``500``), so the rules here must be at least as strict as the CHECKs. Plain functions: no
database access, no commit.

Every problem is reported as ``400 INVALID_SETTINGS`` with ``details.field_errors``: one plain
sentence per field (api-design.md, error-handling.md). The limits marked "proposed" are the ones
issue #69 suggested; the docs give none, so they still need the sports office's confirmation.
"""

import re
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import time
from types import MappingProxyType
from typing import Final

from app.core.errors import ApiError, ErrorCode
from app.core.settings_defaults import SETTINGS_DEFAULTS
from app.models.enums import QuotaScope, Role
from app.schemas.me import HHMM_PATTERN

__all__ = [
    "EDITABLE_SETTINGS",
    "HOURS_ORDER_MESSAGE",
    "ID_APPROVER_ROLE_CHOICES",
    "INT_RULES",
    "INVALID_ID_APPROVER_ROLES_MESSAGE",
    "READ_ONLY_FIELD_MESSAGE",
    "READ_ONLY_SETTINGS_FIELDS",
    "SETTING_MESSAGES",
    "UNKNOWN_FIELD_MESSAGE",
    "IntRule",
    "ParsedPatch",
    "invalid_settings",
    "minutes_open",
    "minutes_words",
    "parse_settings_patch",
    "settings_errors",
    "slot_longer_than_hours_message",
    "validate_id_approver_roles",
    "validate_patch",
    "walk_in_not_shorter_message",
]

ID_APPROVER_ROLE_CHOICES: Final = (Role.SUPER_ADMIN.value, Role.RECEPTION_ADMIN.value)
"""The only values ``id_approver_roles`` may hold, in the order they are stored (permissions.md
§3). ``super_admin`` is required; ``view_only`` and ``student`` can never approve IDs."""

INVALID_ID_APPROVER_ROLES_MESSAGE: Final = (
    "ID approvers must include Super admin and may add Reception admin."
)

EDITABLE_SETTINGS: Final[tuple[str, ...]] = tuple(SETTINGS_DEFAULTS)
"""Every setting a Super admin may change, in the documented order (database.md)."""

READ_ONLY_SETTINGS_FIELDS: Final = frozenset({"id", "updated_at", "updated_by", "updated_by_name"})
"""Row bookkeeping the server sets; a ``PATCH`` naming one is refused."""

_HHMM: Final = re.compile(HHMM_PATTERN)
_TIME_SETTINGS: Final = ("opening_time", "closing_time")


@dataclass(frozen=True, slots=True)
class IntRule:
    """A whole-number setting: ``low..high`` (inclusive), in steps of ``step`` or one of
    ``choices``; ``nullable`` settings may also be ``None``."""

    low: int
    high: int
    step: int = 1
    choices: tuple[int, ...] = ()
    nullable: bool = False

    def allows(self, value: object) -> bool:
        """Whether ``value`` is a valid stored value (``True``/``False`` are not numbers)."""
        if value is None:
            return self.nullable
        if type(value) is not int:
            return False
        if self.choices:
            return value in self.choices
        return self.low <= value <= self.high and value % self.step == 0


# The limits of every whole-number setting. All but no_show_after_mins >= 0 and
# verification_validity_months 1..60 (ADR-012; the same range as its CHECK
# ck_system_settings_validity_months_range) are proposals from #69 (docs/06-open-items.md has no
# values for them); they must stay at least as strict as the CHECKs in database.md.
_BLOCK_STEPS: Final = (5, 10, 15, 20, 30, 60)
INT_RULES: Final[Mapping[str, IntRule]] = MappingProxyType(
    {
        "slot_duration_mins": IntRule(15, 240, step=5),
        "block_granularity_mins": IntRule(
            min(_BLOCK_STEPS), max(_BLOCK_STEPS), choices=_BLOCK_STEPS
        ),
        "max_block_series_days": IntRule(1, 366),
        "default_daily_quota": IntRule(1, 20),
        "max_courts_per_day": IntRule(1, 20, nullable=True),
        "walk_in_cutoff_mins": IntRule(0, 120),
        "self_cancel_cutoff_mins": IntRule(0, 1440),
        "advance_booking_days": IntRule(0, 30),
        "no_show_after_mins": IntRule(0, 240),
        "verification_validity_months": IntRule(1, 60),
        "expiry_reminder_days": IntRule(1, 180),
    }
)


def _rule(key: str) -> IntRule:
    return INT_RULES[key]


SETTING_MESSAGES: Final[Mapping[str, str]] = MappingProxyType(
    {
        "opening_time": "Opening time must be a time like 08:00.",
        "closing_time": "Closing time must be a time like 20:00.",
        "slot_duration_mins": (
            f"A booking must last {_rule('slot_duration_mins').low} to "
            f"{_rule('slot_duration_mins').high} minutes, in steps of "
            f"{_rule('slot_duration_mins').step}."
        ),
        "block_granularity_mins": (
            "Block times can step by "
            + ", ".join(str(step) for step in _BLOCK_STEPS[:-1])
            + f" or {_BLOCK_STEPS[-1]} minutes."
        ),
        "max_block_series_days": (
            f"A repeating block can last {_rule('max_block_series_days').low} to "
            f"{_rule('max_block_series_days').high} days."
        ),
        "quota_scope": "The daily limit must count per sport or per court.",
        "default_daily_quota": (
            f"Each student can book {_rule('default_daily_quota').low} to "
            f"{_rule('default_daily_quota').high} times a day."
        ),
        "max_courts_per_day": (
            f"The courts-per-day limit must be {_rule('max_courts_per_day').low} to "
            f"{_rule('max_courts_per_day').high}, or no limit."
        ),
        "walk_in_cutoff_mins": (
            f"The late booking cutoff must be {_rule('walk_in_cutoff_mins').low} to "
            f"{_rule('walk_in_cutoff_mins').high} minutes."
        ),
        "enable_self_cancellation": "Cancelling by students must be turned on or off.",
        "self_cancel_cutoff_mins": (
            f"The free cancel cutoff must be {_rule('self_cancel_cutoff_mins').low} to "
            f"{_rule('self_cancel_cutoff_mins').high} minutes before the start."
        ),
        "advance_booking_days": (
            f"Students can book {_rule('advance_booking_days').low} to "
            f"{_rule('advance_booking_days').high} days ahead."
        ),
        "no_show_after_mins": (
            f"A no-show can be marked {_rule('no_show_after_mins').low} to "
            f"{_rule('no_show_after_mins').high} minutes after a game starts."
        ),
        "id_approver_roles": INVALID_ID_APPROVER_ROLES_MESSAGE,
        "verification_validity_months": (
            f"Approved access must last {_rule('verification_validity_months').low} to "
            f"{_rule('verification_validity_months').high} months."
        ),
        "expiry_reminder_days": (
            f"The renewal reminder can go {_rule('expiry_reminder_days').low} to "
            f"{_rule('expiry_reminder_days').high} days before access ends."
        ),
    }
)
"""The rule of each setting as a plain sentence: the ``field_errors`` text for a bad value."""

HOURS_ORDER_MESSAGE: Final = "Opening time must be before closing time."
READ_ONLY_FIELD_MESSAGE: Final = "This is set by the server and can't be changed."
UNKNOWN_FIELD_MESSAGE: Final = "This is not a booking rule that can be changed."
_FALLBACK_MESSAGE: Final = "Some booking rules are not valid."


def minutes_words(minutes: int) -> str:
    """``"1 minute"``, ``"50 minutes"``."""
    return f"{minutes} minute" if minutes == 1 else f"{minutes} minutes"


def slot_longer_than_hours_message(open_minutes: int) -> str:
    """``field_errors["slot_duration_mins"]`` when one booking would not fit in the hours."""
    return f"A booking can't last longer than the courts are open ({minutes_words(open_minutes)})."


def walk_in_not_shorter_message(slot_minutes: int) -> str:
    """``field_errors["walk_in_cutoff_mins"]`` when the cutoff is not shorter than a booking."""
    return f"The late booking cutoff must be shorter than a booking ({slot_minutes} minutes)."


def invalid_settings(field_errors: Mapping[str, str]) -> ApiError:
    """``400 INVALID_SETTINGS`` with ``details.field_errors``; the message joins the sentences."""
    sentences = list(dict.fromkeys(field_errors.values()))
    message = " ".join(sentences) if sentences else _FALLBACK_MESSAGE
    return ApiError(
        400,
        ErrorCode.INVALID_SETTINGS,
        message,
        details={"field_errors": dict(field_errors)},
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
        raise _invalid_roles()
    roles: list[object] = list(value)
    if (
        not all(isinstance(role, str) for role in roles)
        or len(set(roles)) != len(roles)
        or not set(roles) <= set(ID_APPROVER_ROLE_CHOICES)
        or Role.SUPER_ADMIN.value not in roles
    ):
        raise _invalid_roles()
    return [role for role in ID_APPROVER_ROLE_CHOICES if role in roles]


def _invalid_roles() -> ApiError:
    return ApiError(400, ErrorCode.INVALID_SETTINGS, INVALID_ID_APPROVER_ROLES_MESSAGE)


class _BadValue(Exception):
    """A value of the wrong type or shape; reported with the setting's sentence."""


def _parse_value(key: str, raw: object) -> object:
    """Convert one JSON value to the Python type stored for ``key`` (ranges are checked later)."""
    if key in _TIME_SETTINGS:
        if not isinstance(raw, str) or not _HHMM.fullmatch(raw):
            raise _BadValue
        hours, minutes = raw.split(":")
        return time(int(hours), int(minutes))
    if key == "quota_scope":
        if not isinstance(raw, str) or raw not in {scope.value for scope in QuotaScope}:
            raise _BadValue
        return QuotaScope(raw)
    if key == "enable_self_cancellation":
        if type(raw) is not bool:
            raise _BadValue
        return raw
    if key == "id_approver_roles":
        try:
            return validate_id_approver_roles(raw)
        except ApiError as exc:
            raise _BadValue from exc
    rule = INT_RULES[key]
    if raw is None and rule.nullable:
        return None
    # JSON true/false are not numbers, and 60.0 is not a whole number of minutes.
    if type(raw) is not int:
        raise _BadValue
    return raw


@dataclass(frozen=True, slots=True)
class ParsedPatch:
    """A ``PATCH /admin/settings`` body split into what parsed and what did not.

    ``values``: each named setting as its stored Python type. ``errors``: ``{key: sentence}`` for
    every read-only or unknown key and every value of the wrong type, in body order.
    """

    values: dict[str, object]
    errors: dict[str, str]


def _printable_key(key: str) -> str:
    """``key`` as it can be sent back in ``field_errors``: JSON allows a lone surrogate
    (``"\\ud800"``), which UTF-8 cannot encode, so each one becomes U+FFFD."""
    return "".join("\ufffd" if "\ud800" <= char <= "\udfff" else char for char in key)


def parse_settings_patch(body: Mapping[str, object]) -> ParsedPatch:
    """Split a ``PATCH /admin/settings`` body into stored Python values and type errors.

    Times become ``datetime.time``, ``quota_scope`` a ``QuotaScope``, ``id_approver_roles`` the
    list ``validate_id_approver_roles()`` returns; ``max_courts_per_day`` may be ``None``
    (unlimited), nothing else may. Only types are checked here and nothing is raised: ranges and
    the rules between settings apply to the merged result (``settings_errors()``), so the caller
    can report every problem in one ``400`` (``validate_patch()``).
    """
    errors: dict[str, str] = {}
    values: dict[str, object] = {}
    for key, raw in body.items():
        if key in READ_ONLY_SETTINGS_FIELDS:
            errors[key] = READ_ONLY_FIELD_MESSAGE
        elif key not in SETTING_MESSAGES:
            errors[_printable_key(key)] = UNKNOWN_FIELD_MESSAGE
        else:
            try:
                values[key] = _parse_value(key, raw)
            except _BadValue:
                errors[key] = SETTING_MESSAGES[key]
    return ParsedPatch(values=values, errors=errors)


def minutes_open(opening: time, closing: time) -> int:
    """Minutes from ``opening`` to ``closing`` on one day (negative when closing is earlier)."""
    return (closing.hour * 60 + closing.minute) - (opening.hour * 60 + opening.minute)


def settings_errors(values: Mapping[str, object], *, skip: Collection[str] = ()) -> dict[str, str]:
    """Check a complete set of settings (every key of ``EDITABLE_SETTINGS``); ``{}`` when valid.

    Returns ``{field: sentence}`` for each setting that breaks its own rule, then for the rules
    between settings: opening before closing (reported on both times), one booking fits in the
    opening hours (on ``slot_duration_mins``) and the late booking cutoff is shorter than a
    booking (on ``walk_in_cutoff_mins``). A shorter leftover at the end of the day is fine: it
    becomes a short final slot when it is at least the cutoff (business-rules.md Rule 1).

    ``skip`` names settings whose sent value did not parse: they are not checked, and neither is
    a rule between settings that involves one (it would compare against the stored value, not
    what was sent).
    """
    missing = [key for key in EDITABLE_SETTINGS if key not in values]
    if missing:
        raise KeyError(f"settings_errors() needs every setting; missing {missing}")
    skipped = frozenset(skip)
    errors: dict[str, str] = {}
    for key in _TIME_SETTINGS:
        if key not in skipped and not isinstance(values[key], time):
            errors[key] = SETTING_MESSAGES[key]
    for key, rule in INT_RULES.items():
        if key not in skipped and not rule.allows(values[key]):
            errors[key] = SETTING_MESSAGES[key]
    if "quota_scope" not in skipped and not isinstance(values["quota_scope"], QuotaScope):
        errors["quota_scope"] = SETTING_MESSAGES["quota_scope"]
    if (
        "enable_self_cancellation" not in skipped
        and type(values["enable_self_cancellation"]) is not bool
    ):
        errors["enable_self_cancellation"] = SETTING_MESSAGES["enable_self_cancellation"]
    if "id_approver_roles" not in skipped:
        try:
            validate_id_approver_roles(values["id_approver_roles"])
        except ApiError:
            errors["id_approver_roles"] = INVALID_ID_APPROVER_ROLES_MESSAGE

    def usable(*keys: str) -> bool:
        """Every key parsed and passed its own rule, so a rule between them can be checked."""
        return all(key not in skipped and key not in errors for key in keys)

    opening, closing = values["opening_time"], values["closing_time"]
    open_minutes: int | None = None
    if (
        usable("opening_time", "closing_time")
        and isinstance(opening, time)
        and isinstance(closing, time)
    ):
        open_minutes = minutes_open(opening, closing)
        if open_minutes <= 0:
            errors["opening_time"] = errors["closing_time"] = HOURS_ORDER_MESSAGE
            open_minutes = None
    slot, walk_in = values["slot_duration_mins"], values["walk_in_cutoff_mins"]
    slot_ok = usable("slot_duration_mins") and isinstance(slot, int)
    walk_in_ok = usable("walk_in_cutoff_mins") and isinstance(walk_in, int)
    if slot_ok and isinstance(slot, int) and open_minutes is not None and slot > open_minutes:
        errors["slot_duration_mins"] = slot_longer_than_hours_message(open_minutes)
    if (
        slot_ok
        and walk_in_ok
        and isinstance(slot, int)
        and isinstance(walk_in, int)
        and walk_in >= slot
    ):
        errors["walk_in_cutoff_mins"] = walk_in_not_shorter_message(slot)
    return errors


def validate_patch(parsed: ParsedPatch, merged: Mapping[str, object]) -> None:
    """Raise one ``400 INVALID_SETTINGS`` with every problem of a ``PATCH``, or return.

    ``merged`` is the stored settings with ``parsed.values`` applied. ``field_errors`` lists the
    parse errors (body order) and then the problems ``settings_errors()`` finds in the merged
    result, leaving out every rule that involves a value that did not parse.
    """
    errors = dict(parsed.errors)
    for key, message in settings_errors(merged, skip=parsed.errors.keys()).items():
        errors.setdefault(key, message)
    if errors:
        raise invalid_settings(errors)
