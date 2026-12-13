"""One plain-English sentence per Activity log row (logging.md "Reading the Activity log"; #71).

``summarize()`` picks the template for the row's ``action_type`` from ``TEMPLATES``, which has an
entry for every ``AuditAction`` (a unit test checks this). An action this code does not know
falls back to ``"{actor} did {action_type} on {target_type} {target_id}"``.

Templates read ``details`` defensively: a missing key or an unexpected value drops that part of
the sentence and never raises, because audit rows are immutable and may predate today's shapes.
Sentences have no trailing full stop and show times in 12-hour IST ("4:00 PM").
"""

import logging
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from datetime import date, datetime
from typing import Any, Final

from app.core.time import to_ist
from app.models.enums import AuditAction, AuditTarget, RejectionCode, Role

__all__ = [
    "SETTINGS_LABEL",
    "SYSTEM_ACTOR",
    "TEMPLATES",
    "SummaryContext",
    "TargetInfo",
    "day_month",
    "fallback_summary",
    "summarize",
    "time_words",
]

logger = logging.getLogger(__name__)

# Who did a system action (``actor_id`` is NULL: the CLI or the worker).
SYSTEM_ACTOR: Final = "System"
# The label of the singleton ``system_settings`` row (the Booking rules page).
SETTINGS_LABEL: Final = "Booking rules"

_MONTHS: Final = (
    "Jan",
    "Feb",
    "Mar",
    "Apr",
    "May",
    "Jun",
    "Jul",
    "Aug",
    "Sep",
    "Oct",
    "Nov",
    "Dec",
)

ROLE_WORDS: Final[Mapping[str, str]] = {
    Role.SUPER_ADMIN: "Super admin",
    Role.RECEPTION_ADMIN: "Reception admin",
    Role.VIEW_ONLY: "View only",
    Role.STUDENT: "Student",
}

REJECTION_WORDS: Final[Mapping[str, str]] = {
    RejectionCode.PHOTO_UNCLEAR: "photo blurry or dark",
    RejectionCode.NOT_AU_ID: "not an AU ID card",
    RejectionCode.NAME_MISMATCH: "name doesn't match",
    RejectionCode.PROGRAM_YEAR_MISMATCH: "programme or year doesn't match",
    RejectionCode.OTHER: "other reason",
}

# ``system_settings`` columns in the words of the Booking rules page (the keys of
# ``SETTINGS_DEFAULTS``; a unit test keeps the two in step).
SETTING_WORDS: Final[Mapping[str, str]] = {
    "opening_time": "opening time",
    "closing_time": "closing time",
    "slot_duration_mins": "booking length",
    "block_granularity_mins": "block time steps",
    "max_block_series_days": "longest repeating block",
    "quota_scope": "how the daily limit counts",
    "default_daily_quota": "bookings per student per day",
    "max_courts_per_day": "different courts per day",
    "walk_in_cutoff_mins": "late booking cutoff",
    "enable_self_cancellation": "student cancellations",
    "self_cancel_cutoff_mins": "free cancellation cutoff",
    "advance_booking_days": "days ahead students can book",
    "no_show_after_mins": "no-show wait",
    "id_approver_roles": "who approves IDs",
    "verification_validity_months": "how long approval lasts",
    "expiry_reminder_days": "expiry reminder",
}

VERIFICATION_WORDS: Final[Mapping[str, str]] = {
    "verified_until": "access end date",
    "program_id": "programme",
    "program": "programme",
    "admission_year": "admission year",
    "verification_status": "ID status",
}

SPORT_WORDS: Final[Mapping[str, str]] = {
    "daily_quota_override": "daily limit",
    "slot_duration_override": "booking length",
}

# Keys of ``details.before`` / ``details.after`` that are context, not a changed field.
_CONTEXT_KEYS: Final = frozenset({"effective_at"})


@dataclass(frozen=True, slots=True)
class TargetInfo:
    """What the Activity log shows for a row's target.

    ``label`` is always set (``"Riya Shah · Badminton Court 1 · 11 Dec, 4:00 PM"``). The parts
    are set only when the target still exists and was looked up: ``name`` is the person, court,
    sport or programme on its own, ``court`` and ``when`` describe a booking or a block.
    """

    label: str
    name: str | None = None
    court: str | None = None
    when: str | None = None

    @property
    def subject(self) -> str:
        """The name when known, else the label."""
        return self.name or self.label


@dataclass(frozen=True, slots=True)
class SummaryContext:
    """Everything a template may use."""

    actor: str
    target: TargetInfo
    target_type: str
    target_id: str
    details: Mapping[str, Any]

    @property
    def before(self) -> Mapping[str, Any]:
        return _mapping(self.details.get("before"))

    @property
    def after(self) -> Mapping[str, Any]:
        return _mapping(self.details.get("after"))

    def changed_keys(self) -> list[str]:
        """Keys of ``before`` and ``after``, in order, without context keys."""
        keys = dict.fromkeys([*self.before, *self.after])
        return [key for key in keys if key not in _CONTEXT_KEYS]

    def value(self, key: str) -> Any:
        """``details[key]``, else ``details.after[key]`` (blocks keep their fields in either)."""
        if key in self.details:
            return self.details[key]
        return self.after.get(key)


Template = Callable[[SummaryContext], str]


# --- Formatting helpers ------------------------------------------------------------------------


def _mapping(value: object) -> Mapping[str, Any]:
    return value if isinstance(value, Mapping) else {}


def _text(value: object) -> str | None:
    """A non-blank string, trimmed, else ``None``."""
    if isinstance(value, str) and value.strip():
        return value.strip()
    return None


def _int(value: object) -> int | None:
    # bool is an int subclass; True is not a count.
    if isinstance(value, int) and not isinstance(value, bool):
        return value
    return None


def _join(parts: Iterable[str]) -> str:
    """``"a"``, ``"a and b"``, ``"a, b and c"`` (duplicates dropped, order kept)."""
    items = list(dict.fromkeys(part for part in parts if part))
    if len(items) <= 1:
        return "".join(items)
    return f"{', '.join(items[:-1])} and {items[-1]}"


def _humanize(key: str) -> str:
    return key.replace("_", " ").strip()


def _possessive(name: str) -> str:
    return f"{name}'s"


def _role(value: object) -> str | None:
    text = _text(value)
    if text is None:
        return None
    return ROLE_WORDS.get(text, _humanize(text))


def day_month(value: date) -> str:
    """``11 Dec``."""
    return f"{value.day} {_MONTHS[value.month - 1]}"


def time_words(value: datetime) -> str:
    """``4:00 PM`` in IST."""
    local = to_ist(value)
    hour = local.hour % 12 or 12
    return f"{hour}:{local.minute:02d} {'AM' if local.hour < 12 else 'PM'}"


def _date_words(value: object) -> str | None:
    """An ISO date (``2027-06-11``) as ``11 Jun 2027``; other strings as they are."""
    text = _text(value)
    if text is None:
        return None
    try:
        parsed = date.fromisoformat(text)
    except ValueError:
        return text
    return f"{day_month(parsed)} {parsed.year}"


def _count_phrase(ctx: SummaryContext) -> str:
    """`` (3 bookings cancelled)`` from ``affected_bookings_count``, else empty."""
    count = _int(ctx.value("affected_bookings_count"))
    if count is None:
        return ""
    if count == 0:
        return " (no bookings cancelled)"
    return f" ({count} booking{'' if count == 1 else 's'} cancelled)"


def _field_words(keys: Iterable[str], words: Mapping[str, str]) -> str:
    return _join(words.get(key, _humanize(key)) for key in keys)


def _booking_parts(ctx: SummaryContext) -> tuple[str, str]:
    """``(student, " (Badminton Court 1, 11 Dec, 4:00 PM)")``, or the label and nothing."""
    target = ctx.target
    if target.name and target.court and target.when:
        return target.name, f" ({target.court}, {target.when})"
    return target.label, ""


def _block_place(ctx: SummaryContext) -> str:
    """``Badminton Court 1 on 12 Dec, 8:00 AM to 12:00 PM``, or the label."""
    target = ctx.target
    if target.court and target.when:
        preposition = "from" if ctx.target_type == AuditTarget.BLOCK_SERIES else "on"
        return f"{target.court} {preposition} {target.when}"
    return target.label


def _active_clause(ctx: SummaryContext, name: str) -> str | None:
    active = ctx.after.get("is_active")
    if active is False:
        return f"closed {name}{_count_phrase(ctx)}"
    if active is True:
        return f"reopened {name}"
    return None


def _rename_clause(ctx: SummaryContext) -> str | None:
    old, new = _text(ctx.before.get("name")), _text(ctx.after.get("name"))
    if old and new:
        return f"renamed {old} to {new}"
    if new:
        return f"renamed it to {new}"
    return None


def _sentence(actor: str, clauses: list[str], default: str) -> str:
    return f"{actor} {_join(clauses) or default}"


# --- Templates ---------------------------------------------------------------------------------


def _id_approved(ctx: SummaryContext) -> str:
    # Bulk approval (#41) writes ``ID_APPROVED`` per student with ``details.bulk = true``.
    if ctx.details.get("bulk") is True:
        return _id_bulk_approved(ctx)
    until = _date_words(ctx.after.get("verified_until"))
    suffix = f" (can book until {until})" if until else ""
    return f"{ctx.actor} approved {_possessive(ctx.target.subject)} ID{suffix}"


def _id_bulk_approved(ctx: SummaryContext) -> str:
    until = _date_words(ctx.after.get("verified_until"))
    suffix = f", can book until {until}" if until else ""
    return f"{ctx.actor} approved {_possessive(ctx.target.subject)} ID (bulk approval{suffix})"


def _reason_suffix(ctx: SummaryContext) -> str:
    code = _text(ctx.details.get("reason_code"))
    words = REJECTION_WORDS.get(code) if code else None
    return f": {words}" if words else ""


def _id_rejected(ctx: SummaryContext) -> str:
    return f"{ctx.actor} rejected {_possessive(ctx.target.subject)} ID{_reason_suffix(ctx)}"


def _access_revoked(ctx: SummaryContext) -> str:
    return f"{ctx.actor} revoked {_possessive(ctx.target.subject)} access{_reason_suffix(ctx)}"


def _verification_updated(ctx: SummaryContext) -> str:
    fields = _field_words(ctx.changed_keys(), VERIFICATION_WORDS) or "verification details"
    until = _date_words(ctx.after.get("verified_until"))
    suffix = f" (can book until {until})" if until else ""
    return f"{ctx.actor} updated {_possessive(ctx.target.subject)} {fields}{suffix}"


def _id_photos_deleted(ctx: SummaryContext) -> str:
    return f"{ctx.actor} deleted {_possessive(ctx.target.subject)} ID photos"


def _no_show(ctx: SummaryContext) -> str:
    student, where = _booking_parts(ctx)
    return f"{ctx.actor} marked {student} as no-show{where}"


def _no_show_undone(ctx: SummaryContext) -> str:
    student, where = _booking_parts(ctx)
    return f"{ctx.actor} undid the no-show for {student}{where}"


def _cancelled_by_staff(ctx: SummaryContext) -> str:
    student, where = _booking_parts(ctx)
    return f"{ctx.actor} cancelled {_possessive(student)} booking{where}"


def _manual_booking(ctx: SummaryContext) -> str:
    student, where = _booking_parts(ctx)
    return f"{ctx.actor} booked a spot for {student}{where}"


def _block_reason(ctx: SummaryContext) -> str:
    reason = _text(ctx.value("reason"))
    return f' for "{reason}"' if reason else ""


def _block_created(ctx: SummaryContext) -> str:
    return f"{ctx.actor} blocked {_block_place(ctx)}{_block_reason(ctx)}{_count_phrase(ctx)}"


def _block_updated(ctx: SummaryContext) -> str:
    return f"{ctx.actor} changed the block on {_block_place(ctx)}{_count_phrase(ctx)}"


def _block_deleted(ctx: SummaryContext) -> str:
    return f"{ctx.actor} removed the block on {_block_place(ctx)}"


def _settings_changed_keys(ctx: SummaryContext) -> list[str]:
    """Changed settings in the order of the Booking rules page (unknown keys last), leaving out a
    key whose value is the same before and after.

    A schedule change keeps both operating hours in ``before`` / ``after`` even if only one
    changed (so utilisation can rebuild each day, #69); the sentence names only the one that did.
    JSONB does not keep key order, so the page order keeps the sentence stable.
    """
    before, after = ctx.before, ctx.after
    changed = [
        key
        for key in ctx.changed_keys()
        if key not in before or key not in after or before[key] != after[key]
    ]
    page_order = {key: index for index, key in enumerate(SETTING_WORDS)}
    return sorted(changed, key=lambda key: page_order.get(key, len(page_order)))


def _settings_updated(ctx: SummaryContext) -> str:
    fields = _field_words(_settings_changed_keys(ctx), SETTING_WORDS)
    suffix = f": {fields}" if fields else ""
    return f"{ctx.actor} changed booking rules{suffix}"


def _sport_created(ctx: SummaryContext) -> str:
    return f"{ctx.actor} added the sport {ctx.target.subject}"


def _sport_updated(ctx: SummaryContext) -> str:
    name = ctx.target.subject
    clauses = [clause for clause in (_rename_clause(ctx), _active_clause(ctx, name)) if clause]
    other = [key for key in ctx.changed_keys() if key not in {"name", "is_active"}]
    if other:
        clauses.append(f"changed {_possessive(name)} {_field_words(other, SPORT_WORDS)}")
    return _sentence(ctx.actor, clauses, f"changed the sport {name}")


def _capacity_words(capacity: int) -> str:
    return "whole court" if capacity == 1 else f"{capacity} players per slot"


def _venue_created(ctx: SummaryContext) -> str:
    capacity = _int(ctx.after.get("capacity"))
    suffix = f" ({_capacity_words(capacity)})" if capacity is not None else ""
    return f"{ctx.actor} added {ctx.target.subject}{suffix}"


def _venue_updated(ctx: SummaryContext) -> str:
    name = ctx.target.subject
    clauses: list[str] = []
    old, new = _int(ctx.before.get("capacity")), _int(ctx.after.get("capacity"))
    if old is not None and new is not None:
        clauses.append(f"changed {name} from {old} to {new} players per slot")
    elif new is not None:
        clauses.append(f"set {name} to {_capacity_words(new)}")
    clauses.extend(c for c in (_rename_clause(ctx), _active_clause(ctx, name)) if c)
    other = [key for key in ctx.changed_keys() if key not in {"capacity", "name", "is_active"}]
    if other:
        clauses.append(f"changed {_possessive(name)} {_field_words(other, {})}")
    return _sentence(ctx.actor, clauses, f"changed {name}")


def _program_created(ctx: SummaryContext) -> str:
    # A programme added switched off is not offered at sign-up (the Programmes page's words).
    hidden = " (hidden from sign-up)" if ctx.after.get("is_active") is False else ""
    return f"{ctx.actor} added the programme {ctx.target.subject}{hidden}"


def _program_updated(ctx: SummaryContext) -> str:
    name = ctx.target.subject
    clauses = [clause for clause in (_rename_clause(ctx),) if clause]
    active = ctx.after.get("is_active")
    if active is False:
        clauses.append(f"turned off the programme {name}")
    elif active is True:
        clauses.append(f"turned on the programme {name}")
    other = [key for key in ctx.changed_keys() if key not in {"name", "is_active"}]
    if other:
        # Programmes are names only (ADR-012), so any other key is shown as stored.
        fields = _field_words(other, {})
        clauses.append(f"changed the programme {_possessive(name)} {fields}")
    return _sentence(ctx.actor, clauses, f"changed the programme {name}")


def _staff_added(ctx: SummaryContext) -> str:
    role = _role(ctx.after.get("role"))
    as_role = f" as {role}" if role else ""
    was_student = _text(ctx.before.get("role")) == Role.STUDENT
    account = " (an existing student account)" if was_student else ""
    return f"{ctx.actor} added {ctx.target.subject}{account} to staff{as_role}"


def _staff_role_changed(ctx: SummaryContext) -> str:
    old, new = _role(ctx.before.get("role")), _role(ctx.after.get("role"))
    who = _possessive(ctx.target.subject)
    if old and new:
        return f"{ctx.actor} changed {who} role from {old} to {new}"
    if new:
        return f"{ctx.actor} changed {who} role to {new}"
    return f"{ctx.actor} changed {who} role"


def _staff_removed(ctx: SummaryContext) -> str:
    old = _role(ctx.before.get("role"))
    was = f" (was {old})" if old else ""
    deleted = " and deleted the unused invitation" if ctx.details.get("deleted") is True else ""
    return f"{ctx.actor} removed {ctx.target.subject} from staff{was}{deleted}"


def _staff_bootstrapped(ctx: SummaryContext) -> str:
    return f"{ctx.target.subject} became a Super admin at first sign-in (SUPER_ADMIN_EMAILS)"


def _super_admin_granted_cli(ctx: SummaryContext) -> str:
    return f"{ctx.target.subject} was made a Super admin from the command line"


TEMPLATES: Final[Mapping[AuditAction, Template]] = {
    AuditAction.ID_APPROVED: _id_approved,
    AuditAction.ID_BULK_APPROVED: _id_bulk_approved,
    AuditAction.ID_REJECTED: _id_rejected,
    AuditAction.VERIFICATION_UPDATED: _verification_updated,
    AuditAction.ACCESS_REVOKED: _access_revoked,
    AuditAction.ID_PHOTOS_DELETED: _id_photos_deleted,
    AuditAction.BOOKING_NO_SHOW: _no_show,
    AuditAction.BOOKING_NO_SHOW_UNDONE: _no_show_undone,
    AuditAction.BOOKING_CANCELLED_BY_STAFF: _cancelled_by_staff,
    AuditAction.BOOKING_MANUAL_CREATED: _manual_booking,
    AuditAction.BLOCK_CREATED: _block_created,
    AuditAction.BLOCK_UPDATED: _block_updated,
    AuditAction.BLOCK_DELETED: _block_deleted,
    AuditAction.SETTINGS_UPDATED: _settings_updated,
    AuditAction.SPORT_CREATED: _sport_created,
    AuditAction.SPORT_UPDATED: _sport_updated,
    AuditAction.VENUE_CREATED: _venue_created,
    AuditAction.VENUE_UPDATED: _venue_updated,
    AuditAction.PROGRAM_CREATED: _program_created,
    AuditAction.PROGRAM_UPDATED: _program_updated,
    AuditAction.STAFF_ADDED: _staff_added,
    AuditAction.STAFF_ROLE_CHANGED: _staff_role_changed,
    AuditAction.STAFF_REMOVED: _staff_removed,
    AuditAction.STAFF_BOOTSTRAPPED: _staff_bootstrapped,
    AuditAction.SUPER_ADMIN_GRANTED_CLI: _super_admin_granted_cli,
}


def fallback_summary(action_type: str, *, actor: str, target_type: str, target_id: str) -> str:
    """The sentence for an action without a template."""
    return f"{actor} did {action_type} on {target_type} {target_id}"


def summarize(action_type: str, ctx: SummaryContext) -> str:
    """The row's sentence; the generic fallback for an unknown action or a template error."""
    try:
        template: Template | None = TEMPLATES[AuditAction(action_type)]
    except ValueError:
        template = None
    if template is not None:
        try:
            sentence = template(ctx)
        except Exception as exc:
            # Never break the page for one odd immutable row. The exception class only: its
            # message or traceback could quote values from details (names, reasons).
            logger.warning(
                "audit summary template failed for %s: %s", action_type, type(exc).__name__
            )
        else:
            if sentence.strip():
                return sentence
    return fallback_summary(
        action_type, actor=ctx.actor, target_type=ctx.target_type, target_id=ctx.target_id
    )
