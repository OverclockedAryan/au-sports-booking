"""Write and read ``audit_logs`` rows (logging.md).

Writing flushes only: the calling service commits. ``add_audit_log()`` is the only code that
creates ``AuditLog`` rows (``record_audit()`` in ``app/services/audit.py`` wraps it); a unit test
checks that. Reading is the Activity log (``list_audit_logs()``, #71); the labels of the targets
it shows come from ``app/repositories/audit_targets.py``.
"""

import uuid
from collections.abc import Collection, Mapping
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from sqlalchemy import ColumnElement, Select, String, and_, cast, func, or_, select, tuple_
from sqlalchemy.dialects.postgresql import distinct_on
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import QueryableAttribute, aliased

from app.db.jsonb import JSONValue, to_jsonb_object
from app.models.admin_block import AdminBlock
from app.models.audit_log import AuditLog
from app.models.booking import Booking
from app.models.enums import AuditAction, AuditTarget, Role
from app.models.program import Program
from app.models.sport import Sport, Venue
from app.models.user import User
from app.repositories.users import LIKE_ESCAPE, escape_like

# Audit rows can never be changed or deleted, so keys that name a secret or an ID photo path are
# refused outright (matched case-insensitively, at any depth).
FORBIDDEN_KEY_PARTS = ("password", "secret", "token", "cookie", "csrf", "jwt", "authorization")
FORBIDDEN_KEYS = frozenset({"id_card_front_path", "id_card_back_path"})


def _reject_sensitive_keys(value: JSONValue) -> None:
    """Raise ``ValueError`` if any object key in ``value`` names a secret or an ID photo path."""
    if isinstance(value, dict):
        for key, item in value.items():
            lowered = key.lower()
            if lowered in FORBIDDEN_KEYS or any(part in lowered for part in FORBIDDEN_KEY_PARTS):
                # The key is safe to name; its value is never echoed.
                raise ValueError(
                    f"Audit details must not include {key!r}: secrets and ID photo paths are "
                    "never written to audit_logs."
                )
            _reject_sensitive_keys(item)
    elif isinstance(value, list):
        for item in value:
            _reject_sensitive_keys(item)


def build_audit_details(
    *,
    before: Mapping[str, object] | None = None,
    after: Mapping[str, object] | None = None,
    **extra: object,
) -> dict[str, JSONValue]:
    """Return ``{"before": ..., "after": ..., **extra}`` as JSON; ``None`` before/after is left out.

    Dates, datetimes (as IST), UUIDs and enum members become JSON strings. Raises ``ValueError``
    if a key anywhere names a secret (password, secret, token, cookie, csrf, jwt, authorization)
    or an ID photo path.
    """
    details: dict[str, object] = {}
    if before is not None:
        details["before"] = before
    if after is not None:
        details["after"] = after
    details.update(extra)
    result = to_jsonb_object(details)
    _reject_sensitive_keys(result)
    return result


async def add_audit_log(
    session: AsyncSession,
    *,
    actor_id: uuid.UUID | None,
    action: AuditAction,
    target_type: AuditTarget,
    target_id: str | int | uuid.UUID,
    before: Mapping[str, object] | None = None,
    after: Mapping[str, object] | None = None,
    **extra: object,
) -> AuditLog:
    """Add an audit row for a staff mutation to the caller's transaction and flush it.

    ``actor_id=None`` records a system action (CLI, worker).

    Call it in the same transaction as the change, so both commit or neither does. ``before`` and
    ``after`` hold only the changed fields; ``extra`` adds context such as ``reason`` or
    ``effective_at``. Rows are append-only, so never pass ID photo paths, tokens, cookies or
    whole user rows; keys that name a secret or an ID photo path raise ``ValueError`` before
    anything is added to the session.
    """
    details = build_audit_details(before=before, after=after, **extra)
    if action == AuditAction.STAFF_ADDED and before is None:
        # #68 distinguishes a new invitation (explicit null) from a promotion.
        details["before"] = None
    row = AuditLog(
        actor_id=actor_id,
        action_type=AuditAction(action).value,
        target_type=AuditTarget(target_type).value,
        target_id=str(target_id),
        details=details,
    )
    session.add(row)
    await session.flush()
    return row


# --- Activity log (GET /admin/audit-logs) ------------------------------------------------------


@dataclass(frozen=True, slots=True)
class AuditLogFilters:
    """Filters of the Activity log; ``None`` means "any".

    ``created_from`` is inclusive and ``created_before`` exclusive (the service turns IST dates
    into these). ``created_through`` is the inclusive upper bound for Python's maximum date.
    ``q`` is already trimmed; ``q_matches_settings`` says whether it also matches the label of the
    ``system_settings`` target, which is fixed text rather than a column.
    """

    actor_id: uuid.UUID | None = None
    action_type: str | None = None
    target_type: str | None = None
    target_id: str | None = None
    created_from: datetime | None = None
    created_before: datetime | None = None
    created_through: datetime | None = None
    q: str | None = None
    q_matches_settings: bool = False


@dataclass(frozen=True, slots=True)
class AuditLogRow:
    """One Activity log row with its actor's current name, email and role (``None`` for a system
    action)."""

    log: AuditLog
    actor_name: str | None
    actor_email: str | None
    actor_role: Role | None


@dataclass(frozen=True, slots=True)
class AuditLogPage:
    rows: list[AuditLogRow]
    total: int


def _ids_as_text(column: Any) -> ColumnElement[str]:
    # target_id is VARCHAR; ids are compared in their text form (str(uuid) / str(int)).
    return cast(column, String)


def _q_condition(q: str, *, matches_settings: bool) -> ColumnElement[bool]:
    """Rows whose actor, stored label or target's current name contains ``q`` (any case).

    ``q`` becomes a bound parameter matched literally (``%`` and ``_`` escaped), never part of
    the SQL text. Each name list is an uncorrelated subquery evaluated once per statement, so
    the per-row work is a hashed id lookup rather than an ``ILIKE`` on joined columns.
    """
    pattern = f"%{escape_like(q)}%"

    def like(column: QueryableAttribute[Any]) -> ColumnElement[bool]:
        return column.ilike(pattern, escape=LIKE_ESCAPE)

    def target_in(target: AuditTarget, ids: Select[str]) -> ColumnElement[bool]:
        return and_(AuditLog.target_type == target.value, AuditLog.target_id.in_(ids))

    # People whose name or email matches: actors, user targets and the students of bookings.
    people = select(User.id).where(or_(like(User.full_name), like(User.email))).cte("q_people")
    court_or_sport = or_(like(Venue.name), like(Sport.name))
    conditions = [
        AuditLog.actor_id.in_(select(people.c.id)),
        AuditLog.details["target_label"].astext.ilike(pattern, escape=LIKE_ESCAPE),
        target_in(AuditTarget.USER, select(_ids_as_text(people.c.id))),
        target_in(
            AuditTarget.BOOKING,
            select(_ids_as_text(Booking.id)).where(Booking.user_id.in_(select(people.c.id))),
        ),
        target_in(
            AuditTarget.VENUE,
            select(_ids_as_text(Venue.id))
            .join(Sport, Sport.id == Venue.sport_id)
            .where(court_or_sport),
        ),
        target_in(AuditTarget.SPORT, select(_ids_as_text(Sport.id)).where(like(Sport.name))),
        target_in(AuditTarget.PROGRAM, select(_ids_as_text(Program.id)).where(like(Program.name))),
        target_in(
            AuditTarget.ADMIN_BLOCK,
            select(_ids_as_text(AdminBlock.id))
            .join(Venue, Venue.id == AdminBlock.venue_id)
            .join(Sport, Sport.id == Venue.sport_id)
            .where(court_or_sport),
        ),
        target_in(
            AuditTarget.BLOCK_SERIES,
            select(_ids_as_text(AdminBlock.recurrence_group_id))
            .join(Venue, Venue.id == AdminBlock.venue_id)
            .join(Sport, Sport.id == Venue.sport_id)
            .where(AdminBlock.recurrence_group_id.is_not(None), court_or_sport),
        ),
    ]
    # A deleted target's visible label can be stored on a later audit row. Search every row for
    # that target by the label shown in the Activity log, not only the deletion row itself.
    stored_label_rows = aliased(AuditLog)
    conditions.append(
        tuple_(AuditLog.target_type, AuditLog.target_id).in_(
            select(stored_label_rows.target_type, stored_label_rows.target_id).where(
                stored_label_rows.details["target_label"].astext.ilike(pattern, escape=LIKE_ESCAPE)
            )
        )
    )
    if matches_settings:
        conditions.append(AuditLog.target_type == AuditTarget.SYSTEM_SETTINGS.value)
    return or_(*conditions)


def _conditions(filters: AuditLogFilters) -> list[ColumnElement[bool]]:
    conditions: list[ColumnElement[bool]] = []
    if filters.actor_id is not None:
        conditions.append(AuditLog.actor_id == filters.actor_id)
    if filters.action_type is not None:
        conditions.append(AuditLog.action_type == filters.action_type)
    if filters.target_type is not None:
        conditions.append(AuditLog.target_type == filters.target_type)
    if filters.target_id is not None:
        conditions.append(AuditLog.target_id == filters.target_id)
    if filters.created_from is not None:
        conditions.append(AuditLog.created_at >= filters.created_from)
    if filters.created_before is not None:
        conditions.append(AuditLog.created_at < filters.created_before)
    if filters.created_through is not None:
        conditions.append(AuditLog.created_at <= filters.created_through)
    if filters.q:
        conditions.append(_q_condition(filters.q, matches_settings=filters.q_matches_settings))
    return conditions


async def list_audit_logs(
    session: AsyncSession, filters: AuditLogFilters, *, page: int, page_size: int
) -> AuditLogPage:
    """One page of audit rows matching ``filters``, newest first (``created_at DESC, id DESC``).

    ``q`` is a case-insensitive substring of the actor's name or email, a stored
    ``details.target_label`` (including a label stored on another row for the same target), or
    the current name of the target: a user's name or email, the
    student of a booking, a court or its sport (courts, blocks, block series), a sport or a
    programme. ``total`` counts every matching row. The caller bounds ``page_size``.
    """
    conditions = _conditions(filters)
    count_stmt = select(func.count()).select_from(AuditLog).where(*conditions)
    total = (await session.execute(count_stmt)).scalar_one()
    actor = aliased(User)
    stmt = (
        select(AuditLog, actor.full_name, actor.email, actor.role)
        .outerjoin(actor, actor.id == AuditLog.actor_id)
        .where(*conditions)
        .order_by(AuditLog.created_at.desc(), AuditLog.id.desc())
        .offset((page - 1) * page_size)
        .limit(page_size)
    )
    rows = [
        AuditLogRow(log=log, actor_name=name, actor_email=email, actor_role=role)
        for log, name, email, role in (await session.execute(stmt)).all()
    ]
    return AuditLogPage(rows=rows, total=total)


async def latest_stored_labels(
    session: AsyncSession, targets: Collection[tuple[str, str]]
) -> dict[tuple[str, str], str]:
    """The newest non-blank text ``details.target_label`` written for each target.

    Keys are ``(target_type, target_id)``; labels are returned as stored (the caller masks them).

    Used for targets whose row is gone: the audit row of the deleting action stored the label,
    and the earlier rows about the same target can show it too.
    """
    if not targets:
        return {}
    label = AuditLog.details["target_label"].astext
    stmt = (
        select(AuditLog.target_type, AuditLog.target_id, label)
        .where(
            tuple_(AuditLog.target_type, AuditLog.target_id).in_(list(targets)),
            # A JSON string only, as for the row's own label (->> would turn 123 into '123').
            func.jsonb_typeof(AuditLog.details["target_label"]) == "string",
            func.length(func.btrim(label)) > 0,
        )
        .order_by(
            AuditLog.target_type,
            AuditLog.target_id,
            AuditLog.created_at.desc(),
            AuditLog.id.desc(),
        )
        .ext(distinct_on(AuditLog.target_type, AuditLog.target_id))
    )
    return {
        (target_type, target_id): text.strip()
        for target_type, target_id, text in (await session.execute(stmt)).all()
    }
