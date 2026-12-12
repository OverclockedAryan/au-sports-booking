"""The single ``system_settings`` row: every booking rule a Super admin can change live.

Every default is a server default, so ``INSERT INTO system_settings (id) VALUES (1)`` yields the
documented defaults (``SETTINGS_DEFAULTS`` in ``app/core/settings_defaults.py``). Columns with no
default stay ``NULL`` ("Not set yet") until the sports department decides them
(docs/06-open-items.md). Read the row on every request through ``app.api.deps.get_settings``;
never cache it.
"""

import uuid
from datetime import datetime, time

from sqlalchemy import CheckConstraint, ForeignKey, SmallInteger, Text, func, text
from sqlalchemy.dialects.postgresql import ARRAY
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.core.time import now_utc
from app.db.base import Base, enum_column
from app.models.enums import QuotaScope, Role
from app.models.user import User

# Primary key of the one row (ck_system_settings_singleton).
SETTINGS_ID = 1


class SystemSettings(Base):
    """Live-editable booking rules (database.md ``system_settings``, business-rules.md).

    Not settings, so no columns: the 3-minute self-cancel grace window (a fixed rule), court
    ``capacity`` (on ``venues``) and ID-photo retention (kept until a Super admin deletes them).
    """

    __tablename__ = "system_settings"
    __table_args__ = (
        # CHECK names get the "ck_system_settings_" prefix from the naming convention.
        CheckConstraint("id = 1", name="singleton"),
        CheckConstraint("quota_scope IN ('per_sport', 'per_court')", name="quota_scope"),
        # ID checks always keep a Super admin approver; view_only and student can never be added;
        # each role is listed once (migration 0012). The same rule as
        # app.services.settings_rules.validate_id_approver_roles (400 INVALID_SETTINGS).
        CheckConstraint(
            "array_ndims(id_approver_roles) = 1 "
            "AND id_approver_roles @> ARRAY['super_admin']::text[] "
            "AND id_approver_roles <@ ARRAY['super_admin', 'reception_admin']::text[] "
            "AND cardinality(id_approver_roles) "
            "= CASE WHEN 'reception_admin' = ANY (id_approver_roles) THEN 2 ELSE 1 END",
            name="id_approver_roles_valid",
        ),
        # Backstops for rules the settings API enforces with 400 INVALID_SETTINGS (#69).
        CheckConstraint("opening_time < closing_time", name="hours_order"),
        CheckConstraint(
            "slot_duration_mins > 0 AND block_granularity_mins > 0 AND max_block_series_days > 0",
            name="positive_durations",
        ),
        CheckConstraint(
            "walk_in_cutoff_mins >= 0 AND self_cancel_cutoff_mins >= 0 "
            "AND advance_booking_days >= 0 AND no_show_after_mins >= 0 "
            "AND expiry_reminder_days >= 0",
            name="non_negative",
        ),
        CheckConstraint(
            "default_daily_quota >= 1 AND (max_courts_per_day IS NULL OR max_courts_per_day >= 1)",
            name="quota_positive",
        ),
        CheckConstraint(
            "verification_validity_months IS NULL OR verification_validity_months > 0",
            name="validity_positive",
        ),
        CheckConstraint(
            "(academic_year_end_month IS NULL) = (academic_year_end_day IS NULL)",
            name="year_end_pair",
        ),
        # Exact calendar validity (no 30 February) is the settings API's job (#69).
        CheckConstraint(
            "academic_year_end_month IS NULL OR (academic_year_end_month BETWEEN 1 AND 12 "
            "AND academic_year_end_day BETWEEN 1 AND 31)",
            name="year_end_range",
        ),
    )

    # Server defaults are written exactly as in migration 0007. PostgreSQL reports the TIME and
    # TEXT[] ones normalised ('08:00:00'::time without time zone); Alembic's PostgreSQL comparison
    # then asks the server whether the two are equal, so `alembic check` stays clean.

    # Always SETTINGS_ID; a plain INTEGER key with no sequence.
    id: Mapped[int] = mapped_column(primary_key=True, autoincrement=False)
    # Operating hours in IST: first slot start and last slot end.
    opening_time: Mapped[time] = mapped_column(server_default=text("'08:00'"))
    closing_time: Mapped[time] = mapped_column(server_default=text("'20:00'"))
    slot_duration_mins: Mapped[int] = mapped_column(server_default=text("60"))
    # Step for block start and end times.
    block_granularity_mins: Mapped[int] = mapped_column(server_default=text("15"))
    # Longest span of a recurring block series (~6 months).
    max_block_series_days: Mapped[int] = mapped_column(server_default=text("183"))
    quota_scope: Mapped[QuotaScope] = mapped_column(
        enum_column(QuotaScope, 10),
        server_default=text("'per_sport'"),
    )
    # Bookings per student per sport (or court) per day; sports.daily_quota_override wins.
    default_daily_quota: Mapped[int] = mapped_column(server_default=text("1"))
    # NULL = unlimited.
    max_courts_per_day: Mapped[int | None]
    # Minimum minutes left to book a slot that has started.
    walk_in_cutoff_mins: Mapped[int] = mapped_column(server_default=text("15"))
    enable_self_cancellation: Mapped[bool] = mapped_column(server_default=text("true"))
    # 0 = any time before the start.
    self_cancel_cutoff_mins: Mapped[int] = mapped_column(server_default=text("30"))
    # 0 = same day only.
    advance_booking_days: Mapped[int] = mapped_column(server_default=text("0"))
    # Staff can mark a no-show only this many minutes after the slot starts.
    no_show_after_mins: Mapped[int] = mapped_column(server_default=text("10"))
    # Staff roles that may use ID checks (permissions.md §3). Assign a new list to change it
    # (in-place changes to the list are not tracked by the ORM), validated first with
    # app.services.settings_rules.validate_id_approver_roles.
    id_approver_roles: Mapped[list[str]] = mapped_column(
        ARRAY(Text),
        server_default=text("'{super_admin,reception_admin}'"),
    )
    # No default: NULL until decided (open item #46; 6 months proposed).
    verification_validity_months: Mapped[int | None]
    # No default: NULL until decided (open item #46). Both set or both NULL.
    academic_year_end_month: Mapped[int | None] = mapped_column(SmallInteger)
    academic_year_end_day: Mapped[int | None] = mapped_column(SmallInteger)
    expiry_reminder_days: Mapped[int] = mapped_column(server_default=text("30"))
    # The last Super admin who saved.
    updated_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", name="fk_system_settings_updated_by_users")
    )
    updated_at: Mapped[datetime] = mapped_column(
        default=now_utc,
        onupdate=now_utc,
        server_default=func.now(),
    )

    updater: Mapped[User | None] = relationship()

    @property
    def approver_roles(self) -> frozenset[Role]:
        """``id_approver_roles`` as ``Role`` members; raises ``ValueError`` on an unknown value.

        Permission checks must not use this: they use
        ``app.auth.permissions.effective_id_approver_roles``, which always counts ``super_admin``
        and ignores unknown values.
        """
        return frozenset(Role(role) for role in self.id_approver_roles)

    @property
    def academic_year_end(self) -> tuple[int, int] | None:
        """``(month, day)`` of the academic year end, or ``None`` while it is not set yet."""
        if self.academic_year_end_month is None or self.academic_year_end_day is None:
            return None
        return (self.academic_year_end_month, self.academic_year_end_day)
