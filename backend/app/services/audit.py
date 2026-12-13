"""Audit helper used by every staff mutation (logging.md "Database Audit Trail").

``record_audit()`` adds the ``audit_logs`` row to the caller's session and never commits, so a
change and its audit row commit or roll back together. Call it from the service that owns the
transaction, after the change and before the commit.
"""

import uuid
from collections.abc import Mapping, Sequence
from dataclasses import dataclass

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.request_id import get_request_id
from app.db.jsonb import JSONValue, to_jsonb
from app.models.audit_log import AuditLog
from app.models.enums import AuditAction, AuditTarget
from app.models.user import User
from app.repositories.audit_logs import add_audit_log

__all__ = [
    "AuditAction",
    "AuditEntry",
    "AuditTarget",
    "changed_fields",
    "record_audit",
    "record_audit_batch",
]

# Keys of ``details`` (or arguments of the repository) that ``extra`` may not override.
_RESERVED_EXTRA_KEYS = frozenset(
    {
        "session",
        "actor_id",
        "action",
        "target_type",
        "target_id",
        "before",
        "after",
        "request_id",
        "target_label",
    }
)
TARGET_LABEL_MAX_LENGTH = 200
_MISSING = object()


@dataclass(frozen=True, slots=True)
class AuditEntry:
    """One target of a bulk operation, with its own changed fields."""

    target_id: str | int | uuid.UUID
    before: Mapping[str, object] | None = None
    after: Mapping[str, object] | None = None
    target_label: str | None = None


def _same_json(left: JSONValue, right: JSONValue) -> bool:
    """Equality as JSONB compares: ``true`` is not ``1`` (although ``True == 1`` in Python), while
    ``1`` and ``1.0`` are the same number."""
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, dict) and isinstance(right, dict):
        return left.keys() == right.keys() and all(_same_json(left[k], right[k]) for k in left)
    if isinstance(left, list) and isinstance(right, list):
        return len(left) == len(right) and all(
            _same_json(a, b) for a, b in zip(left, right, strict=True)
        )
    return left == right


def changed_fields(
    before: Mapping[str, object], after: Mapping[str, object]
) -> tuple[dict[str, object], dict[str, object]]:
    """Return ``(before, after)`` limited to the keys whose value changed.

    Values are compared as stored (enum members equal their value, ``UUID`` its string, and a
    boolean never equals a number). A key present on one side only appears on that side only.
    Returned values are the originals; the JSON conversion happens in ``record_audit()``.
    """
    old: dict[str, object] = {}
    new: dict[str, object] = {}
    for key in dict.fromkeys([*before, *after]):
        old_value = before.get(key, _MISSING)
        new_value = after.get(key, _MISSING)
        if (
            old_value is not _MISSING
            and new_value is not _MISSING
            and _same_json(to_jsonb(old_value), to_jsonb(new_value))
        ):
            continue
        if old_value is not _MISSING:
            old[key] = old_value
        if new_value is not _MISSING:
            new[key] = new_value
    return old, new


def _checked_extra(
    extra: Mapping[str, object] | None, target_label: str | None
) -> dict[str, object]:
    merged = dict(extra) if extra is not None else {}
    reserved = sorted(_RESERVED_EXTRA_KEYS.intersection(merged))
    if reserved:
        raise ValueError(f"Audit extra must not use the reserved keys {reserved}.")
    if target_label is not None:
        label = target_label.strip()
        if not label or len(label) > TARGET_LABEL_MAX_LENGTH:
            raise ValueError(f"Audit target_label must be 1-{TARGET_LABEL_MAX_LENGTH} characters.")
        merged["target_label"] = label
    request_id = get_request_id()
    if request_id is not None:
        merged["request_id"] = request_id
    return merged


async def record_audit(
    session: AsyncSession,
    *,
    actor: User | None,
    action: AuditAction,
    target_type: AuditTarget,
    target_id: str | int | uuid.UUID,
    before: Mapping[str, object] | None = None,
    after: Mapping[str, object] | None = None,
    extra: Mapping[str, object] | None = None,
    target_label: str | None = None,
) -> AuditLog:
    """Add one audit row to ``session`` (flushed, never committed) and return it.

    ``actor=None`` records a system action (CLI, worker). ``details`` is
    ``{"before": ..., "after": ..., **extra, "target_label": ..., "request_id": ...}`` as JSON:
    pass only the changed fields (see ``changed_fields()``), except for operating-schedule
    changes, which pass the complete before/after hours plus ``effective_at`` in ``extra``.
    ``request_id`` comes from the request context and is left out outside a request.

    ``target_label`` (1-200 characters) is what the Activity log shows for the target. Pass it
    only when the action deletes the target row (a deleted block, an unused staff invitation):
    otherwise the log looks the label up from the live row when it is read, so a later name
    change or personal-data deletion (ADR-011) also reaches the log. Never pass a student's
    name: audit rows can never be edited.

    Raises ``ValueError`` if a key names a secret or an ID photo path (store
    ``"photos": "present"`` instead), if ``extra`` uses a reserved key, or if ``target_label`` is
    blank or too long.
    """
    return await add_audit_log(
        session,
        actor_id=actor.id if actor is not None else None,
        action=action,
        target_type=target_type,
        target_id=target_id,
        before=before,
        after=after,
        **_checked_extra(extra, target_label),
    )


async def record_audit_batch(
    session: AsyncSession,
    *,
    actor: User | None,
    action: AuditAction,
    target_type: AuditTarget,
    entries: Sequence[AuditEntry],
    extra: Mapping[str, object] | None = None,
    batch_id: uuid.UUID | None = None,
) -> list[AuditLog]:
    """Write one audit row per affected target, all sharing ``details.batch_id`` (a UUID).

    For bulk operations such as approving many students at once. ``batch_id`` defaults to a new
    ``uuid4()``. Nothing is committed.
    """
    shared = {**(extra or {}), "batch_id": batch_id or uuid.uuid4()}
    rows: list[AuditLog] = []
    for entry in entries:
        rows.append(
            await record_audit(
                session,
                actor=actor,
                action=action,
                target_type=target_type,
                target_id=entry.target_id,
                before=entry.before,
                after=entry.after,
                extra=shared,
                target_label=entry.target_label,
            )
        )
    return rows
