"""``GET /me`` response body (api-design.md "Health & Auth"), also the ``POST /auth/google`` body.

Every key is always present; a value that does not apply is ``null``.
``tests/unit/test_me_schema.py`` pins the keys and checks the api-design.md example against these
models. The frontend mirror, the ``Me`` type in ``frontend/src/lib/api/types.ts``, is not checked
automatically: a key change updates the models, api-design.md, that type and the test in the same
PR. Built by ``app.services.me.build_me_response``.

No ID card paths, ever: the client only learns ``onboarding_complete``.
"""

import uuid
from datetime import date
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from app.auth.permissions import Permission
from app.models.enums import QuotaScope, Role, VerificationStatus

__all__ = ["HHMM_PATTERN", "HhMm", "MeProgram", "MeResponse", "MeSettings"]

HHMM_PATTERN = r"^([01][0-9]|2[0-3]):[0-5][0-9]$"
HhMm = Annotated[str, Field(pattern=HHMM_PATTERN, examples=["08:00"])]
"""A wall-clock time in IST as ``"HH:MM"`` (24-hour)."""


class _ResponseModel(BaseModel):
    """Response bodies are built by the server only: unknown fields are a bug, not input."""

    model_config = ConfigDict(extra="forbid")


class MeProgram(_ResponseModel):
    """The student's programme, kept even after a Super admin deactivates it."""

    id: int
    name: str
    duration_years: int


class MeSettings(_ResponseModel):
    """The ``system_settings`` values the student and staff screens need, read on every request.

    The ten api-design.md fields plus ``default_daily_quota`` (Profile & rules, S12) and
    ``walk_in_cutoff_mins`` (Profile & rules and the confirm sheet).
    """

    opening_time: HhMm
    closing_time: HhMm
    slot_duration_mins: int
    block_granularity_mins: int
    quota_scope: QuotaScope
    # null = unlimited.
    max_courts_per_day: int | None
    enable_self_cancellation: bool
    # 0 = any time before the start.
    self_cancel_cutoff_mins: int
    # 0 = same day only.
    advance_booking_days: int
    no_show_after_mins: int
    default_daily_quota: int
    walk_in_cutoff_mins: int


class MeResponse(_ResponseModel):
    """The signed-in user: who they are, where the app routes them and what it may show.

    Student verification extras (``id_card_uploaded_at``, the rejection, an effective
    ``EXPIRED``) are added by #37 as new fields here and in ``build_me_response``.
    """

    id: uuid.UUID
    email: str
    # From Google; null only if Google sent no name.
    full_name: str | None
    role: Role
    verification_status: VerificationStatus
    # A calendar date in IST; always null for staff (they never expire).
    verified_until: date | None
    program: MeProgram | None
    admission_year: int | None
    # Always true for staff (they never onboard).
    onboarding_complete: bool
    # Staff: the effective permissions, sorted. Students: []. A UI hint only; every endpoint
    # still checks on the server.
    permissions: list[Permission]
    settings: MeSettings
