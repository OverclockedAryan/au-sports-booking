"""``GET /me`` response body (api-design.md "Health & Auth"), also the ``POST /auth/google`` body.

Every key is always present; a value that does not apply is ``null``.
``tests/unit/test_me_schema.py`` pins the keys and checks the api-design.md example against these
models. The frontend mirror, the ``Me`` type in ``frontend/src/lib/api/types.ts``, is not checked
automatically: a key change updates the models, api-design.md, that type and the test in the same
PR. Built by ``app.services.me.build_me_response``.

No ID card paths, ever: the client only learns ``onboarding_complete``.
"""

import uuid
from datetime import date, datetime
from typing import Annotated

from pydantic import BaseModel, ConfigDict, Field

from app.auth.permissions import Permission
from app.models.enums import QuotaScope, RejectionCode, Role, VerificationStatus

__all__ = ["HHMM_PATTERN", "HhMm", "MeProgram", "MeRejection", "MeResponse", "MeSettings"]

HHMM_PATTERN = r"^([01][0-9]|2[0-3]):[0-5][0-9]$"
HhMm = Annotated[str, Field(pattern=HHMM_PATTERN, examples=["08:00"])]
"""A wall-clock time in IST as ``"HH:MM"`` (24-hour)."""


class _ResponseModel(BaseModel):
    """Response bodies are built by the server only: unknown fields are a bug, not input."""

    model_config = ConfigDict(extra="forbid")


class MeProgram(_ResponseModel):
    """The student's programme, kept even after a Super admin deactivates it.

    A name only: programmes have no length since ADR-012 (#148).
    """

    id: int
    name: str


class MeRejection(_ResponseModel):
    """Why the student's ID photos were not accepted ("Photos not accepted", S11).

    Plain text written by staff: render it as text, never HTML. Never says who rejected.
    """

    reason_code: RejectionCode
    message: str
    # ISO 8601 in IST, e.g. "2026-12-11T15:02:00+05:30".
    rejected_at: datetime | None


class MeSettings(_ResponseModel):
    """The ``system_settings`` values the student and staff screens need, read on every request.

    The api-design.md fields, including ``max_block_series_days`` (Block courts, for Reception
    admins who cannot read ``GET /admin/settings``), plus ``default_daily_quota`` (Profile &
    rules, S12), ``walk_in_cutoff_mins`` (Profile & rules and the confirm sheet) and
    ``verification_validity_months`` (the "renew every 6 months" copy on Profile and re-verify).
    """

    opening_time: HhMm
    closing_time: HhMm
    slot_duration_mins: int
    block_granularity_mins: int
    max_block_series_days: int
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
    # Everyone renews their ID check every this many months (ADR-012; 6 by default).
    verification_validity_months: int


class MeResponse(_ResponseModel):
    """The signed-in user: who they are, where the app routes them and what it may show.

    ``verification_status`` is the *effective* status (``app.services.verification``): an
    ``APPROVED`` student past ``verified_until`` reads ``EXPIRED`` before the nightly sweep runs.
    ``id_card_uploaded_at`` and ``rejection`` are student fields, always ``null`` for staff.
    """

    id: uuid.UUID
    email: str
    # From Google at first sign-in (name, given + family name, or the email's local part); null
    # only for a staff row added on Staff & roles that has not signed in yet.
    full_name: str | None
    role: Role
    verification_status: VerificationStatus
    # A calendar date in IST; always null for staff (they never expire).
    verified_until: date | None
    program: MeProgram | None
    admission_year: int | None
    # Always true for staff (they never onboard).
    onboarding_complete: bool
    # When both ID photos were last sent (ISO 8601, IST; S04 "Sent"); null until then and for staff.
    id_card_uploaded_at: datetime | None
    # Set only while the student is REVOKED (S11); null otherwise and for staff.
    rejection: MeRejection | None
    # Staff: the effective permissions, sorted. Students: []. A UI hint only; every endpoint
    # still checks on the server.
    permissions: list[Permission]
    settings: MeSettings
