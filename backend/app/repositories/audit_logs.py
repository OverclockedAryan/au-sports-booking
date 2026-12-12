"""Write ``audit_logs`` rows (logging.md). Flushes only: the calling service commits."""

import uuid
from collections.abc import Mapping

from sqlalchemy.ext.asyncio import AsyncSession

from app.db.jsonb import JSONValue, to_jsonb_object
from app.models.audit_log import AuditLog
from app.models.enums import AuditAction, AuditTarget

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
