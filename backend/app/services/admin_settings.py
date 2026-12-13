"""Booking rules: read and live-update ``system_settings`` (``/admin/settings``, #69).

``update_settings()`` locks the singleton row (``SELECT ... FOR UPDATE``), merges the request into
the stored values, validates the merged result (``app.services.settings_rules``), saves it with
``updated_by`` / ``updated_at`` and writes one ``SETTINGS_UPDATED`` audit row in the same
transaction. A request that changes nothing saves nothing and writes no audit row.

Nothing is cached between requests: every request reads the row (``get_settings``), so a change
applies from the next request on every API worker, including ``GET /me`` and the ID check routes
that follow ``id_approver_roles``.

Audit ``details`` (logging.md, database.md ``audit_logs``): ``before`` / ``after`` hold only the
changed settings, except when ``opening_time`` or ``closing_time`` changes: then both times are in
``before`` and ``after`` (even if only one changed) and ``effective_at`` is the moment of the save,
so historical utilisation can rebuild each day's operating windows (booking-engine.md §1). Times
are written as the API shows them (``"HH:MM"``).
"""

from collections.abc import Mapping
from datetime import date, datetime, time
from typing import Final

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import to_ist
from app.models.enums import AuditAction, AuditTarget
from app.models.system_settings import SETTINGS_ID, SystemSettings
from app.models.user import User
from app.repositories import bookings as bookings_repo
from app.repositories import users as users_repo
from app.repositories.system_settings import get_system_settings, get_system_settings_for_update
from app.schemas.admin_settings import AdminSettings, SettingsUpdateResult
from app.services.audit import changed_fields, record_audit
from app.services.settings_rules import (
    EDITABLE_SETTINGS,
    minutes_words,
    parse_settings_patch,
    validate_patch,
)
from app.services.slots import SettingsSnapshot, generate_windows

__all__ = [
    "NO_SHOW_AFTER_GAMES_END_WARNING",
    "NO_SHOW_WAIT_SETTINGS",
    "QUOTA_LOWERED_WARNING",
    "SCHEDULE_SETTINGS",
    "SLOT_SHAPE_SETTINGS",
    "bookings_keep_times_warning",
    "build_admin_settings",
    "get_admin_settings",
    "no_show_after_games_end_warning",
    "settings_values",
    "short_final_slot_no_show_warning",
    "update_settings",
]

SCHEDULE_SETTINGS: Final = ("opening_time", "closing_time")
"""The operating hours. Changing either is a schedule change: the audit row keeps both times
before and after, and ``effective_at``."""

SLOT_SHAPE_SETTINGS: Final = (*SCHEDULE_SETTINGS, "slot_duration_mins")
"""Changing any of these moves the slots; booked spots keep their original times (Rule 1)."""

NO_SHOW_WAIT_SETTINGS: Final = (
    "no_show_after_mins",
    *SLOT_SHAPE_SETTINGS,
    "walk_in_cutoff_mins",
)
"""Changing any of these can make the no-show wait as long as a game (``walk_in_cutoff_mins``
decides whether a short final slot is offered)."""

NO_SHOW_AFTER_GAMES_END_WARNING: Final = (
    "With these values, no-shows can only be marked after games end."
)
QUOTA_LOWERED_WARNING: Final = "Bookings already made stay; the lower limit applies to new ones."


def _hhmm(value: time) -> str:
    return value.strftime("%H:%M")


def settings_values(row: SystemSettings) -> dict[str, object]:
    """Every editable setting of ``row`` as stored, with its own copy of the roles list."""
    values = {key: getattr(row, key) for key in EDITABLE_SETTINGS}
    values["id_approver_roles"] = list(row.id_approver_roles)
    return values


def build_admin_settings(row: SystemSettings, updated_by_name: str | None) -> AdminSettings:
    """The ``GET /admin/settings`` body for ``row``; times as ``"HH:MM"``, ``updated_at`` IST."""
    return AdminSettings(
        opening_time=_hhmm(row.opening_time),
        closing_time=_hhmm(row.closing_time),
        slot_duration_mins=row.slot_duration_mins,
        block_granularity_mins=row.block_granularity_mins,
        max_block_series_days=row.max_block_series_days,
        quota_scope=row.quota_scope,
        default_daily_quota=row.default_daily_quota,
        max_courts_per_day=row.max_courts_per_day,
        walk_in_cutoff_mins=row.walk_in_cutoff_mins,
        enable_self_cancellation=row.enable_self_cancellation,
        self_cancel_cutoff_mins=row.self_cancel_cutoff_mins,
        advance_booking_days=row.advance_booking_days,
        no_show_after_mins=row.no_show_after_mins,
        id_approver_roles=list(row.id_approver_roles),
        verification_validity_months=row.verification_validity_months,
        expiry_reminder_days=row.expiry_reminder_days,
        updated_by_name=updated_by_name,
        updated_at=to_ist(row.updated_at),
    )


async def _updated_by_name(session: AsyncSession, row: SystemSettings) -> str | None:
    if row.updated_by is None:
        return None
    updater = await users_repo.get_user_by_id(session, row.updated_by)
    return updater.full_name if updater is not None else None


async def get_admin_settings(session: AsyncSession) -> AdminSettings:
    """Every booking rule, read from the database for this request."""
    row = await get_system_settings(session)
    return build_admin_settings(row, await _updated_by_name(session, row))


def bookings_keep_times_warning(counts: Mapping[date, int], today: date) -> str | None:
    """The warning that booked spots keep their times, or ``None`` when there are none.

    For example "12 bookings later today keep their original times."

    ``counts`` is ``CONFIRMED`` bookings that have not ended, per IST date. Bookings on a later
    date (an advance booking window) make it "upcoming" instead of "later today".
    """
    total = sum(counts.values())
    if total == 0:
        return None
    noun = "booking" if total == 1 else "bookings"
    verb = "keeps its" if total == 1 else "keep their"
    if all(day <= today for day in counts):
        return f"{total} {noun} later today {verb} original times."
    return f"{total} upcoming {noun} {verb} original times."


def short_final_slot_no_show_warning(minutes: int) -> str:
    """The no-show warning when only the shorter last game of the day is affected."""
    return (
        "With these values, no-shows for the shorter last game of the day "
        f"({minutes_words(minutes)}) can only be marked after it ends."
    )


def no_show_after_games_end_warning(values: Mapping[str, object], day: date) -> str | None:
    """Warn when ``no_show_after_mins`` is not shorter than a game (``None`` otherwise).

    Compares with the slot length and, when the hours don't divide evenly, with the shorter final
    slot (``08:10``-``20:00`` with 60-minute slots ends with a 50-minute game). Uses the global
    slot length; per-sport overrides are not considered. ``values`` must be valid settings.
    """
    no_show_after, slot = values["no_show_after_mins"], values["slot_duration_mins"]
    opening, closing = values["opening_time"], values["closing_time"]
    walk_in = values["walk_in_cutoff_mins"]
    if not (
        isinstance(no_show_after, int)
        and isinstance(slot, int)
        and isinstance(walk_in, int)
        and isinstance(opening, time)
        and isinstance(closing, time)
    ):
        raise TypeError("no_show_after_games_end_warning() needs valid settings.")
    if no_show_after >= slot:
        return NO_SHOW_AFTER_GAMES_END_WARNING
    windows = generate_windows(day, SettingsSnapshot(opening, closing, slot, walk_in))
    shortest = min((window.minutes for window in windows), default=slot)
    if no_show_after >= shortest:
        return short_final_slot_no_show_warning(shortest)
    return None


def _quota_lowered(before: Mapping[str, object], after: Mapping[str, object]) -> bool:
    old_quota, new_quota = before["default_daily_quota"], after["default_daily_quota"]
    if isinstance(old_quota, int) and isinstance(new_quota, int) and new_quota < old_quota:
        return True
    old_courts, new_courts = before["max_courts_per_day"], after["max_courts_per_day"]
    if new_courts is None:
        return False
    # None means unlimited, so any number is lower.
    return old_courts is None or (
        isinstance(old_courts, int) and isinstance(new_courts, int) and new_courts < old_courts
    )


async def _warnings(
    session: AsyncSession,
    before: Mapping[str, object],
    after: Mapping[str, object],
    changed: Mapping[str, object],
    now: datetime,
) -> list[str]:
    """Plain warnings about a valid change (business-rules.md Rules 1, 2 and 9); never errors."""
    warnings: list[str] = []
    if any(key in changed for key in SLOT_SHAPE_SETTINGS):
        counts = await bookings_repo.count_confirmed_not_ended_by_date(session, now)
        if (keep := bookings_keep_times_warning(counts, to_ist(now).date())) is not None:
            warnings.append(keep)
    if any(key in changed for key in NO_SHOW_WAIT_SETTINGS) and (
        no_show := no_show_after_games_end_warning(after, to_ist(now).date())
    ):
        warnings.append(no_show)
    if _quota_lowered(before, after):
        warnings.append(QUOTA_LOWERED_WARNING)
    return warnings


def _audit_values(values: Mapping[str, object]) -> dict[str, object]:
    """Settings for ``audit_logs.details``: times as ``"HH:MM"``, like the API."""
    return {
        key: _hhmm(value) if isinstance(value, time) else value for key, value in values.items()
    }


async def update_settings(
    session: AsyncSession,
    *,
    actor: User,
    body: Mapping[str, object],
    now: datetime,
) -> SettingsUpdateResult:
    """Apply a partial ``PATCH /admin/settings`` body; Super admins only (checked by the route).

    Raises ``400 INVALID_SETTINGS`` (``details.field_errors``) for an unknown or read-only field,
    a badly typed value, or a merged result that breaks a rule; nothing is saved then. Otherwise
    saves the changed settings, writes one ``SETTINGS_UPDATED`` audit row and commits.
    """
    parsed = parse_settings_patch(body)
    row = await get_system_settings_for_update(session)
    before = settings_values(row)
    after = before | parsed.values
    validate_patch(parsed, after)

    old, new = changed_fields(before, after)
    if not new:
        # Nothing changed: no save, no audit row, no warnings. The lock ends with the request.
        return SettingsUpdateResult(
            settings=build_admin_settings(row, await _updated_by_name(session, row)),
            warnings=[],
        )

    warnings = await _warnings(session, before, after, new, now)
    extra: dict[str, object] = {}
    if any(key in new for key in SCHEDULE_SETTINGS):
        for key in SCHEDULE_SETTINGS:
            old[key] = before[key]
            new[key] = after[key]
        extra["effective_at"] = now

    for key in EDITABLE_SETTINGS:
        if key in new:
            setattr(row, key, after[key])
    row.updated_by = actor.id
    row.updated_at = now
    await record_audit(
        session,
        actor=actor,
        action=AuditAction.SETTINGS_UPDATED,
        target_type=AuditTarget.SYSTEM_SETTINGS,
        target_id=SETTINGS_ID,
        before=_audit_values(old),
        after=_audit_values(new),
        extra=extra,
    )
    result = SettingsUpdateResult(
        settings=build_admin_settings(row, actor.full_name),
        warnings=warnings,
    )
    await session.commit()
    return result
