"""Bookings on shared-capacity courts (database.md ``bookings``; ADR-008)."""

import uuid
from datetime import date, datetime

from sqlalchemy import CheckConstraint, ForeignKey, Index, SmallInteger, Text, text
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.db.base import Base, CreatedAt, UUIDPrimaryKey, enum_column
from app.models.enums import BookingStatus
from app.models.sport import Sport, Venue
from app.models.user import User


class Booking(UUIDPrimaryKey, CreatedAt, Base):
    """One row = one player's spot.

    The venue row lock in the booking service is the main guard (booking-engine.md §2); the two
    partial unique indexes are its backstop and ignore non-``CONFIRMED`` rows, so a cancelled or
    no-show spot can be booked again. Deliberately no ``EXCLUDE`` constraint (ADR-008) and no
    check of ``spot_no`` against ``venues.capacity``.
    """

    __tablename__ = "bookings"
    __table_args__ = (
        # CHECK names get the "ck_bookings_" prefix from the naming convention.
        CheckConstraint("spot_no >= 1", name="spot_no_min"),
        CheckConstraint(
            "status IN ('CONFIRMED', 'CANCELLED_BY_USER', 'CANCELLED_BY_ADMIN', 'NO_SHOW')",
            name="status",
        ),
        CheckConstraint("(status = 'NO_SHOW') = (no_show_at IS NOT NULL)", name="no_show_at"),
        CheckConstraint("start_time < end_time", name="time_order"),
        CheckConstraint(
            "status <> 'CANCELLED_BY_ADMIN' OR cancellation_reason IS NOT NULL",
            name="admin_cancel_has_reason",
        ),
        # A student holds at most one spot per slot (409 ALREADY_BOOKED_THIS_SLOT).
        Index(
            "uq_bookings_venue_start_user",
            "venue_id",
            "start_time",
            "user_id",
            unique=True,
            postgresql_where=text("status = 'CONFIRMED'"),
        ),
        # No two bookings share a spot; spot_no is only assigned in 1..capacity, so this caps a
        # slot at the court's capacity (409 SLOT_FULL).
        Index(
            "uq_bookings_venue_start_spot",
            "venue_id",
            "start_time",
            "spot_no",
            unique=True,
            postgresql_where=text("status = 'CONFIRMED'"),
        ),
        # Daily quota checks (CONFIRMED and NO_SHOW both count).
        Index(
            "idx_bookings_user_date_sport",
            "user_id",
            "booking_date",
            "sport_id",
            postgresql_where=text("status IN ('CONFIRMED', 'NO_SHOW')"),
        ),
        # Today board and staff roster.
        Index("idx_bookings_venue_date", "venue_id", "booking_date", "status"),
    )

    user_id: Mapped[uuid.UUID] = mapped_column(ForeignKey("users.id", ondelete="RESTRICT"))
    venue_id: Mapped[int] = mapped_column(ForeignKey("venues.id", ondelete="RESTRICT"))
    # Copied from the venue by the booking service.
    sport_id: Mapped[int] = mapped_column(ForeignKey("sports.id"))
    # IST date of start_time, always derived server-side.
    booking_date: Mapped[date]
    start_time: Mapped[datetime]
    end_time: Mapped[datetime]
    # Bookkeeping number in 1..capacity, chosen by the server (lowest free), never by the client.
    # After a capacity cut, existing rows may keep a higher number.
    spot_no: Mapped[int] = mapped_column(SmallInteger)
    status: Mapped[BookingStatus] = mapped_column(
        enum_column(BookingStatus, 20),
        default=BookingStatus.CONFIRMED,
        server_default=text("'CONFIRMED'"),
    )
    # Required for CANCELLED_BY_ADMIN and sent as-is in the cancellation email; the optional
    # student reason for CANCELLED_BY_USER. Staff input, treated as plain text.
    cancellation_reason: Mapped[str | None] = mapped_column(Text)
    # Set together when staff mark NO_SHOW and cleared together on undo.
    no_show_at: Mapped[datetime | None]
    no_show_by: Mapped[uuid.UUID | None] = mapped_column(ForeignKey("users.id"))

    user: Mapped[User] = relationship(foreign_keys="Booking.user_id")
    venue: Mapped[Venue] = relationship()
    sport: Mapped[Sport] = relationship()
    no_show_staff: Mapped[User | None] = relationship(foreign_keys="Booking.no_show_by")
