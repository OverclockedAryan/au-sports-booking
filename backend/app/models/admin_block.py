"""Super-admin blocks that close a whole court for a time range (database.md ``admin_blocks``)."""

import uuid
from datetime import date, datetime

from sqlalchemy import CheckConstraint, ForeignKey, Index, Text, text
from sqlalchemy.dialects.postgresql import ExcludeConstraint
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, CreatedAt, UUIDPrimaryKey
from app.models.sport import Venue
from app.models.user import User


class AdminBlock(UUIDPrimaryKey, CreatedAt, Base):
    """One blocked court on one IST date; a block on three courts is three rows.

    A block takes the whole court whatever its capacity. A recurring series is the set of rows
    sharing ``recurrence_group_id`` (at most one row per court per date); its weekdays and date
    range are not stored.
    """

    __tablename__ = "admin_blocks"
    __table_args__ = (
        # CHECK names get the "ck_admin_blocks_" prefix from the naming convention.
        CheckConstraint("start_time < end_time", name="time_order"),
        # Backstop only (btrim strips spaces); the API validates the reason and caps its length.
        CheckConstraint("length(btrim(reason)) > 0", name="reason_not_blank"),
        # Two blocks on one court never overlap; touching blocks are fine because the range is
        # half-open. NOT DEFERRABLE, so it is checked row by row, even inside one multi-row
        # UPDATE. A violation (23P01) maps to 409 SLOT_UNAVAILABLE. The naming convention has no
        # key for exclusion constraints, so the name is used as given.
        ExcludeConstraint(
            ("venue_id", "="),
            (text("tstzrange(start_time, end_time)"), "&&"),
            name="ex_admin_blocks_no_overlap",
            using="gist",
        ),
        # Slot generation, the Today board and the Block courts list: a court's blocks on a date.
        Index("idx_blocks_venue_date", "venue_id", "block_date"),
        # Editing or deleting a whole series.
        Index(
            "idx_blocks_recurrence_group",
            "recurrence_group_id",
            postgresql_where=text("recurrence_group_id IS NOT NULL"),
        ),
    )

    venue_id: Mapped[int] = mapped_column(ForeignKey("venues.id", ondelete="RESTRICT"))
    # Shared by every row of one recurring series; NULL for a one-off block.
    recurrence_group_id: Mapped[uuid.UUID | None]
    block_date: Mapped[date]  # IST date
    start_time: Mapped[datetime]
    end_time: Mapped[datetime]
    # Shown to students ("Practice", "WSP") and copied into cancelled bookings; plain text.
    reason: Mapped[str] = mapped_column(Text)
    # The staff member with BLOCK_COURTS who saved it: a Super admin or a Reception admin (#146).
    created_by: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id"))

    venue: Mapped[Venue] = relationship()
    creator: Mapped[User] = relationship()
