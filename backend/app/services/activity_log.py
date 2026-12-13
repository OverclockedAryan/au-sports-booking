"""The Activity log: who changed what, when, before and after (api-design.md; #71).

``list_activity()`` reads one page of ``audit_logs`` (Super admins only; the router checks
``VIEW_AUDIT_LOG``), then for each row:

- looks up the target's label: the stored ``details.target_label`` if the action deleted the row,
  else the target's *current* name (a person, court, sport, programme, booking or block), else
  the newest label another audit row stored for the same (deleted) target, else
  ``"<target_type> <target_id>"``. Student names are never copied into the immutable audit
  rows, so a personal-data deletion (ADR-011) also clears them from this page;
- writes the plain-English ``summary`` (``app/services/audit_summaries.py``);
- masks secrets and ID photo paths in ``details`` should an old row hold any.

Nothing here logs ``details``, names or the search text.
"""

import re
import uuid
from collections import defaultdict
from collections.abc import Iterable
from datetime import date, datetime, time, timedelta
from typing import Any, Final

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ApiError, ErrorCode
from app.core.time import IST, to_ist
from app.models.enums import AuditAction, AuditTarget
from app.repositories import audit_logs as audit_repo
from app.repositories import audit_targets
from app.repositories.audit_logs import (
    FORBIDDEN_KEY_PARTS,
    FORBIDDEN_KEYS,
    AuditLogFilters,
    AuditLogRow,
)
from app.repositories.audit_targets import CourtName, UserName
from app.schemas.audit_logs import AuditLogItem, AuditLogList
from app.services.audit_summaries import (
    SETTINGS_LABEL,
    SYSTEM_ACTOR,
    SummaryContext,
    TargetInfo,
    day_month,
    summarize,
    time_words,
)
from app.storage.id_cards import ID_CARD_PATH_PATTERN, is_valid_relative_path

__all__ = [
    "DATE_RANGE_INVALID",
    "MAX_DETAILS_DEPTH",
    "REDACTED",
    "SEARCH_TOO_SHORT",
    "TRUNCATED",
    "court_label",
    "list_activity",
    "redact_details",
]

SEARCH_MIN_LENGTH: Final = 2
SEARCH_MAX_LENGTH: Final = 100
SEARCH_TOO_SHORT: Final = "Search needs at least 2 characters."
SEARCH_TOO_LONG: Final = "Search must be no more than 100 characters."
SEARCH_BAD_CHARACTER: Final = "Search can't contain that character."
TARGET_ID_BAD_CHARACTER: Final = "target_id can't contain that character."
DATE_RANGE_INVALID: Final = "from_date must be on or before to_date."
REDACTED: Final = "[REDACTED]"
TRUNCATED: Final = "[TRUNCATED]"
# Objects and lists nested deeper than this in details are cut to TRUNCATED. Helper-written
# details are a few levels deep; a hand-written row nested hundreds of levels deep would break
# the JSON response (a 500 on every page that shows it, for good: audit rows never change).
MAX_DETAILS_DEPTH: Final = 32
UNKNOWN_ACTOR: Final = "A former staff member"

# Same shape as the logging redaction filter (app/core/logging.py).
_JWT_RE: Final = re.compile(r"eyJ[A-Za-z0-9_-]+(?:\.[A-Za-z0-9_-]+){1,2}")
# A stored ID photo path anywhere inside a string ("deleted 3f/3f9c….webp", "/data/3f/….webp"),
# in any case: the storage format without its anchors.
_PHOTO_PATH_RE: Final = re.compile(ID_CARD_PATH_PATTERN.removeprefix("^").removesuffix("$"), re.I)
# Target types by id kind (database.md); venues, sports and programmes have SERIAL (int4) ids.
_UUID_TARGETS: Final = frozenset(
    {AuditTarget.USER, AuditTarget.BOOKING, AuditTarget.ADMIN_BLOCK, AuditTarget.BLOCK_SERIES}
)
_INT_TARGETS: Final = frozenset({AuditTarget.VENUE, AuditTarget.SPORT, AuditTarget.PROGRAM})
_MAX_INT_ID: Final = 2**31 - 1

type TargetKey = tuple[str, str]


# --- Redaction ---------------------------------------------------------------------------------


def _is_sensitive_key(key: str) -> bool:
    lowered = key.lower()
    return lowered in FORBIDDEN_KEYS or any(part in lowered for part in FORBIDDEN_KEY_PARTS)


def _mask_text(text: str) -> str:
    """``text`` with every ID photo path and JWT-looking string replaced by ``REDACTED``."""
    if is_valid_relative_path(text):
        return REDACTED
    return _JWT_RE.sub(REDACTED, _PHOTO_PATH_RE.sub(REDACTED, text))


def _redact(value: Any, depth: int = 0) -> Any:
    if isinstance(value, dict | list) and depth >= MAX_DETAILS_DEPTH:
        return TRUNCATED
    if isinstance(value, dict):
        redacted: dict[str, Any] = {}
        for key, item in value.items():
            name = str(key)
            masked = _mask_text(name)
            # A key that names a secret, or that is itself a path or a token, hides its value.
            sensitive = masked != name or _is_sensitive_key(name)
            redacted[masked] = REDACTED if sensitive else _redact(item, depth + 1)
        return redacted
    if isinstance(value, list):
        return [_redact(item, depth + 1) for item in value]
    if isinstance(value, str):
        return _mask_text(value)
    return value


def redact_details(details: object) -> dict[str, Any]:
    """``details`` with secret-named keys, ID photo paths and JWT-like strings masked.

    A key that is or contains a path or a JWT is masked too, and so is its value. Objects and
    lists nested deeper than ``MAX_DETAILS_DEPTH`` become ``TRUNCATED``.

    ``add_audit_log()`` already refuses such keys, so this only guards rows written some other
    way (an old migration, a manual fix). Anything that is not a JSON object becomes ``{}``.
    """
    if not isinstance(details, dict):
        return {}
    redacted: dict[str, Any] = _redact(details)
    return redacted


# --- Target labels -----------------------------------------------------------------------------


def court_label(court: CourtName) -> str:
    """``Badminton Court 1``; ``Table Tennis · Table 1`` when the court name lacks the sport."""
    venue, sport = court.venue_name.strip(), court.sport_name.strip()
    if sport.casefold() in venue.casefold():
        return venue
    return f"{sport} · {venue}"


def _person(name: UserName) -> str | None:
    full_name = (name.full_name or "").strip()
    return full_name or (name.email or "").strip() or None


# Only the canonical text of an id (what record_audit() writes: str(uuid) / str(int)) names a
# target. The target_id filter and q compare that text exactly, and two spellings of one id on a
# page ("7" and "07") would otherwise fight over one label.


def _as_uuid(value: str) -> uuid.UUID | None:
    try:
        parsed = uuid.UUID(value)
    except ValueError:
        return None
    return parsed if str(parsed) == value else None


def _as_int(value: str) -> int | None:
    if not (value.isascii() and value.isdigit()):
        return None
    number = int(value)
    return number if 0 < number <= _MAX_INT_ID and str(number) == value else None


def _stored_label(details: dict[str, Any]) -> str | None:
    label = details.get("target_label")
    if isinstance(label, str) and label.strip():
        return label.strip()
    return None


async def _resolve_targets(
    session: AsyncSession, keys: Iterable[TargetKey]
) -> dict[TargetKey, TargetInfo]:
    """Current labels for the targets on one page (one query per target type present)."""
    uuids: dict[str, dict[uuid.UUID, str]] = defaultdict(dict)
    ints: dict[str, dict[int, str]] = defaultdict(dict)
    for target_type, target_id in set(keys):
        if target_type in _UUID_TARGETS and (parsed := _as_uuid(target_id)) is not None:
            uuids[target_type][parsed] = target_id
        elif target_type in _INT_TARGETS and (number := _as_int(target_id)) is not None:
            ints[target_type][number] = target_id

    found: dict[TargetKey, TargetInfo] = {}

    users = await audit_targets.user_names(session, uuids[AuditTarget.USER].keys())
    for user_id, name in users.items():
        if (person := _person(name)) is not None:
            key = (AuditTarget.USER.value, uuids[AuditTarget.USER][user_id])
            found[key] = TargetInfo(label=person, name=person)

    bookings = await audit_targets.booking_targets(session, uuids[AuditTarget.BOOKING].keys())
    for booking_id, booking in bookings.items():
        student = _person(booking.student) or "A student"
        court = court_label(booking.court)
        start = to_ist(booking.start_time)
        when = f"{day_month(start.date())}, {time_words(start)}"
        key = (AuditTarget.BOOKING.value, uuids[AuditTarget.BOOKING][booking_id])
        found[key] = TargetInfo(
            label=f"{student} · {court} · {when}", name=student, court=court, when=when
        )

    blocks = await audit_targets.block_targets(session, uuids[AuditTarget.ADMIN_BLOCK].keys())
    for block_id, block in blocks.items():
        court = court_label(block.court)
        start = to_ist(block.start_time)
        until = time_words(block.end_time)
        when = f"{day_month(start.date())}, {time_words(start)} to {until}"
        key = (AuditTarget.ADMIN_BLOCK.value, uuids[AuditTarget.ADMIN_BLOCK][block_id])
        found[key] = TargetInfo(label=f"{court} · {when}", court=court, when=when)

    series = await audit_targets.series_targets(session, uuids[AuditTarget.BLOCK_SERIES].keys())
    for group_id, item in series.items():
        court = court_label(item.court) if item.court_count == 1 else f"{item.court_count} courts"
        when = f"{day_month(item.first_date)} to {day_month(item.last_date)} (repeating)"
        key = (AuditTarget.BLOCK_SERIES.value, uuids[AuditTarget.BLOCK_SERIES][group_id])
        found[key] = TargetInfo(label=f"{court} · {when}", court=court, when=when)

    venues = await audit_targets.venue_names(session, ints[AuditTarget.VENUE].keys())
    for venue_id, court_name in venues.items():
        court = court_label(court_name)
        key = (AuditTarget.VENUE.value, ints[AuditTarget.VENUE][venue_id])
        found[key] = TargetInfo(label=court, name=court)

    for target, lookup in (
        (AuditTarget.SPORT, audit_targets.sport_names),
        (AuditTarget.PROGRAM, audit_targets.program_names),
    ):
        for number, title in (await lookup(session, ints[target].keys())).items():
            found[(target.value, ints[target][number])] = TargetInfo(label=title, name=title)

    return found


def _target_info(
    log_target: TargetKey, details: dict[str, Any], resolved: dict[TargetKey, TargetInfo]
) -> TargetInfo:
    """The row's own stored label, else the live row, else ``"<target_type> <target_id>"``."""
    if (stored := _stored_label(details)) is not None:
        # A snapshot written when the action deleted the row: shown as it was.
        return TargetInfo(label=stored)
    target_type, target_id = log_target
    if target_type == AuditTarget.SYSTEM_SETTINGS:
        return TargetInfo(label=SETTINGS_LABEL, name=SETTINGS_LABEL)
    return resolved.get(log_target) or TargetInfo(label=f"{target_type} {target_id}")


async def _labels_of_deleted_targets(
    session: AsyncSession, rows: list[AuditLogRow], resolved: dict[TargetKey, TargetInfo]
) -> None:
    """Add to ``resolved`` the label another audit row stored for a target that is gone.

    For example, the ``STAFF_ADDED`` row of an invitation that was later removed (and deleted)
    shows the email the ``STAFF_REMOVED`` row stored.
    """
    missing = {
        (row.log.target_type, row.log.target_id)
        for row in rows
        if row.log.target_type != AuditTarget.SYSTEM_SETTINGS
        and (row.log.target_type, row.log.target_id) not in resolved
        and _stored_label(row.log.details if isinstance(row.log.details, dict) else {}) is None
    }
    for key, label in (await audit_repo.latest_stored_labels(session, missing)).items():
        # Masked like the row's own details: the label was read straight from another row.
        resolved[key] = TargetInfo(label=_mask_text(label))


def _actor_words(row: AuditLogRow) -> str:
    if row.log.actor_id is None:
        return SYSTEM_ACTOR
    name = (row.actor_name or "").strip()
    return name or (row.actor_email or "").strip() or UNKNOWN_ACTOR


# --- The page ----------------------------------------------------------------------------------


def _filters(
    *,
    actor_id: uuid.UUID | None,
    action_type: AuditAction | None,
    target_type: AuditTarget | None,
    target_id: str | None,
    from_date: date | None,
    to_date: date | None,
    q: str | None,
) -> AuditLogFilters:
    if from_date is not None and to_date is not None and from_date > to_date:
        raise ApiError(422, ErrorCode.VALIDATION_ERROR, DATE_RANGE_INVALID)
    term = q.strip() if q is not None else None
    if term is not None and len(term) < SEARCH_MIN_LENGTH:
        raise ApiError(422, ErrorCode.VALIDATION_ERROR, SEARCH_TOO_SHORT)
    if term is not None and len(term) > SEARCH_MAX_LENGTH:
        raise ApiError(422, ErrorCode.VALIDATION_ERROR, SEARCH_TOO_LONG)
    # PostgreSQL text cannot hold NUL: the query would fail with a 500 (same rule as ID checks).
    if term is not None and "\x00" in term:
        raise ApiError(422, ErrorCode.VALIDATION_ERROR, SEARCH_BAD_CHARACTER)
    if target_id is not None and "\x00" in target_id:
        raise ApiError(422, ErrorCode.VALIDATION_ERROR, TARGET_ID_BAD_CHARACTER)
    created_from = None
    if from_date is not None and from_date != date.min:
        # Midnight IST on 1 Jan of year 1 is still year 0 in UTC, which the driver cannot send
        # (a 500). Every timestamp Python can hold is later, so that day means "no lower bound".
        created_from = datetime.combine(from_date, time.min, tzinfo=IST)
    # datetime.max + a day overflows. Preserve inclusive date semantics at the Python boundary
    # with an explicit inclusive timestamp instead of constructing the next midnight.
    created_before = None
    created_through = None
    if to_date is not None:
        if to_date == date.max:
            created_through = datetime.combine(to_date, time.max, tzinfo=IST)
        else:
            created_before = datetime.combine(to_date + timedelta(days=1), time.min, tzinfo=IST)
    return AuditLogFilters(
        actor_id=actor_id,
        action_type=action_type.value if action_type is not None else None,
        target_type=target_type.value if target_type is not None else None,
        target_id=target_id,
        # Dates are whole IST days, both ends inclusive.
        created_from=created_from,
        created_before=created_before,
        created_through=created_through,
        q=term or None,
        q_matches_settings=term is not None and term.casefold() in SETTINGS_LABEL.casefold(),
    )


async def list_activity(
    session: AsyncSession,
    *,
    actor_id: uuid.UUID | None = None,
    action_type: AuditAction | None = None,
    target_type: AuditTarget | None = None,
    target_id: str | None = None,
    from_date: date | None = None,
    to_date: date | None = None,
    q: str | None = None,
    page: int = 1,
    page_size: int = 25,
) -> AuditLogList:
    """One page of the Activity log, newest first.

    ``from_date`` / ``to_date`` are inclusive IST dates (``422 VALIDATION_ERROR`` if reversed);
    ``q`` is trimmed and needs 2-100 characters; ``q`` and ``target_id`` may not contain a NUL
    (``422`` otherwise). The router bounds ``page`` and ``page_size`` and validates
    ``action_type`` / ``target_type`` against the enums.
    """
    filters = _filters(
        actor_id=actor_id,
        action_type=action_type,
        target_type=target_type,
        target_id=target_id,
        from_date=from_date,
        to_date=to_date,
        q=q,
    )
    result = await audit_repo.list_audit_logs(session, filters, page=page, page_size=page_size)
    resolved = await _resolve_targets(
        session, ((row.log.target_type, row.log.target_id) for row in result.rows)
    )
    await _labels_of_deleted_targets(session, result.rows, resolved)
    items: list[AuditLogItem] = []
    for row in result.rows:
        log = row.log
        details = redact_details(log.details)
        target = _target_info((log.target_type, log.target_id), details, resolved)
        context = SummaryContext(
            actor=_actor_words(row),
            target=target,
            target_type=log.target_type,
            target_id=log.target_id,
            details=details,
        )
        items.append(
            AuditLogItem(
                id=log.id,
                actor_id=log.actor_id,
                actor_name=row.actor_name,
                actor_email=row.actor_email,
                actor_role=row.actor_role,
                action_type=log.action_type,
                target_type=log.target_type,
                target_id=log.target_id,
                target_label=target.label,
                summary=summarize(log.action_type, context),
                details=details,
                created_at=to_ist(log.created_at),
            )
        )
    return AuditLogList(items=items, total=result.total, page=page, page_size=page_size)
