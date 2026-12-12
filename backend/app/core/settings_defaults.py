"""Documented default of every ``system_settings`` value (database.md, business-rules.md).

Migration 0007 writes these as server defaults, so ``INSERT INTO system_settings (id) VALUES (1)``
yields exactly this mapping; the seed (#20) and the tests rely on that. Keys are the setting
columns; ``id``, ``updated_by`` and ``updated_at`` are row bookkeeping, not settings.

``None`` means "no default": the value stays ``NULL`` ("Not set yet") until the sports department
decides it (docs/06-open-items.md). Never replace one with a guess.

``SETTINGS_DEFAULTS`` is read-only and shared by the whole process. To build or reset a row, use
``settings_defaults()``, which returns a fresh dict with its own copy of every mutable value
(``id_approver_roles``), e.g. ``SystemSettings(id=SETTINGS_ID, **settings_defaults())``.
"""

import copy
from collections.abc import Mapping
from datetime import time
from types import MappingProxyType

from app.models.enums import QuotaScope, Role

SETTINGS_DEFAULTS: Mapping[str, object] = MappingProxyType(
    {
        "opening_time": time(8, 0),
        "closing_time": time(20, 0),
        "slot_duration_mins": 60,
        "block_granularity_mins": 15,
        "max_block_series_days": 183,
        "quota_scope": QuotaScope.PER_SPORT,
        "default_daily_quota": 1,
        "max_courts_per_day": None,  # unlimited
        "walk_in_cutoff_mins": 15,
        "enable_self_cancellation": True,
        "self_cancel_cutoff_mins": 30,
        "advance_booking_days": 0,  # same day only
        "no_show_after_mins": 10,
        "id_approver_roles": [Role.SUPER_ADMIN.value, Role.RECEPTION_ADMIN.value],
        "verification_validity_months": None,  # open item #46 (6 proposed)
        "academic_year_end_month": None,  # open item #46
        "academic_year_end_day": None,  # open item #46
        "expiry_reminder_days": 30,
    }
)


def settings_defaults() -> dict[str, object]:
    """Return a new, independent copy of ``SETTINGS_DEFAULTS`` that the caller may change."""
    return copy.deepcopy(dict(SETTINGS_DEFAULTS))
