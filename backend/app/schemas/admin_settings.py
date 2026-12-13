"""Booking rules schemas (``/api/v1/admin/settings``, api-design.md; #69).

The ``PATCH`` body is a plain JSON object checked by
``app.services.settings_rules.parse_settings_patch`` rather than by a Pydantic model: an unknown,
read-only or badly typed field must answer ``400 INVALID_SETTINGS`` with ``details.field_errors``
(one sentence per field), not the framework's ``422 VALIDATION_ERROR``.
"""

from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict

from app.models.enums import QuotaScope, Role
from app.schemas.me import HhMm

__all__ = ["AdminSettings", "IdApproverRole", "SettingsUpdateResult"]

type IdApproverRole = Literal[Role.SUPER_ADMIN, Role.RECEPTION_ADMIN]


class _ResponseModel(BaseModel):
    """Response bodies are built by the server only: unknown fields are a bug, not input."""

    model_config = ConfigDict(extra="forbid")


class AdminSettings(_ResponseModel):
    """Every booking rule in ``system_settings`` (database.md), plus who saved it last and when.

    ``null`` is returned as ``null``: today only ``max_courts_per_day`` can be ``null``, meaning
    unlimited. ``verification_validity_months`` is never ``null`` (ADR-012).
    """

    opening_time: HhMm
    closing_time: HhMm
    slot_duration_mins: int
    block_granularity_mins: int
    max_block_series_days: int
    quota_scope: QuotaScope
    default_daily_quota: int
    # null = unlimited.
    max_courts_per_day: int | None
    walk_in_cutoff_mins: int
    enable_self_cancellation: bool
    # 0 = any time before the start.
    self_cancel_cutoff_mins: int
    # 0 = same day only.
    advance_booking_days: int
    no_show_after_mins: int
    # Always contains super_admin, which comes first.
    id_approver_roles: list[IdApproverRole]
    verification_validity_months: int
    expiry_reminder_days: int
    # The last Super admin who saved; null before anyone has (the seed writes the row).
    updated_by_name: str | None
    # ISO 8601 in IST, e.g. "2026-12-11T15:55:00+05:30".
    updated_at: datetime


class SettingsUpdateResult(_ResponseModel):
    """Response of ``PATCH /api/v1/admin/settings``: the saved rules and plain warnings.

    Warnings never block a save; ``[]`` when there is nothing to say (always for a ``PATCH`` that
    changes nothing).
    """

    settings: AdminSettings
    warnings: list[str]
