"""``GET /admin/home``: the task-first staff Home (#62; api-design.md "Home & Numbers").

"Needs you now" cards first, then today's numbers. The cards a role cannot act on are ``null``,
decided here from the caller's permissions (never from the UI): ``ids_waiting`` needs
``REVIEW_IDS`` (the roles in ``id_approver_roles``), ``upcoming_blocks`` needs ``BLOCK_COURTS``
(Super and Reception admins). ``starting_soon`` and ``today`` are for every staff role.

Read-only: no locks, no commit. A fixed number of queries however many courts, slots, bookings
and blocks there are (no per-court query): the active courts, today's blocks on them, today's
``CONFIRMED`` bookings on them, one aggregate over today's and last week's bookings, the students
whose access ends soon, and, by permission, the ID queue, the upcoming blocks and the students
those blocks cancelled. Slots come from the #49 generator (``app.services.slots``), so the
numbers match ``GET /slots``: per-sport slot lengths, a short last slot, blocks, the walk-in
cutoff.

Privacy: aggregates only. Bookings are reduced to counts and blocks to court names and reasons.
"""

import uuid
from collections.abc import Iterable, Mapping, Sequence
from dataclasses import dataclass
from datetime import date, datetime, timedelta
from typing import Final

from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.permissions import Permission
from app.core.time import to_ist
from app.models.sport import Sport, Venue
from app.models.system_settings import SystemSettings
from app.repositories import admin_blocks as blocks_repo
from app.repositories import bookings as bookings_repo
from app.repositories import sports as sports_repo
from app.repositories import users as users_repo
from app.repositories.admin_blocks import UpcomingBlock
from app.repositories.bookings import DayBooking
from app.schemas.staff_home import (
    IdsWaitingOut,
    StaffHomeOut,
    StartingSoonOut,
    StartingSoonSlotOut,
    TodayNumbersOut,
    UpcomingBlockOut,
    UpcomingBlocksOut,
)
from app.services.slots import (
    BlockSpan,
    Segment,
    SettingsSnapshot,
    build_day_segments,
    is_past,
    spots_offered,
)

UPCOMING_BLOCK_WINDOW: Final = timedelta(days=7)
"""``upcoming_blocks`` covers blocks that start within this long from now (and have not ended)."""
UPCOMING_BLOCKS_SHOWN: Final = 3
"""At most this many ``upcoming_blocks.items``, soonest first."""
SAME_WEEKDAY_LAST_WEEK: Final = timedelta(days=7)
COURT_LABEL: Final = "{sport} · {court}"
"""How a court is named in ``upcoming_blocks.items[].venue_names``, e.g. "Badminton · Court 2"."""


@dataclass(frozen=True, slots=True)
class CourtDay:
    """One active court of an active sport with today's segments and ``CONFIRMED`` bookings."""

    sport_id: int
    sport_name: str
    venue_id: int
    venue_name: str
    capacity: int
    segments: tuple[Segment, ...]
    bookings: tuple[DayBooking, ...]

    def booked_count(self, segment: Segment) -> int:
        """``CONFIRMED`` bookings overlapping the segment (half-open), as ``GET /slots`` counts."""
        return sum(
            1 for b in self.bookings if b.start_time < segment.end and b.end_time > segment.start
        )

    def spots_left(self, segment: Segment) -> int:
        return max(self.capacity - self.booked_count(segment), 0)


def build_court_days(
    day: date,
    settings: SettingsSnapshot,
    courts: Sequence[tuple[Sport, Venue]],
    blocks: Iterable[tuple[int, BlockSpan]],
    bookings: Iterable[DayBooking],
) -> list[CourtDay]:
    """Today's segments and bookings for each court, in the order of ``courts``.

    ``blocks`` are ``(venue_id, BlockSpan)`` pairs for ``day``; ``bookings`` the ``CONFIRMED``
    bookings of ``day`` on those courts.
    """
    blocks_by_court: dict[int, list[BlockSpan]] = {}
    for venue_id, span in blocks:
        blocks_by_court.setdefault(venue_id, []).append(span)
    bookings_by_court: dict[int, list[DayBooking]] = {}
    for booking in bookings:
        bookings_by_court.setdefault(booking.venue_id, []).append(booking)
    return [
        CourtDay(
            sport_id=sport.id,
            sport_name=sport.name,
            venue_id=venue.id,
            venue_name=venue.name,
            capacity=venue.capacity,
            segments=tuple(
                build_day_segments(
                    day,
                    settings,
                    sport.slot_duration_override,
                    blocks_by_court.get(venue.id, ()),
                )
            ),
            bookings=tuple(bookings_by_court.get(venue.id, ())),
        )
        for sport, venue in courts
    ]


def starting_soon(courts: Sequence[CourtDay], now: datetime) -> StartingSoonOut | None:
    """The earliest open slot start strictly after ``now`` today, across every court.

    ``slots`` are the open (not blocked) slots of every court that start then, each with its own
    end (sports may have different slot lengths). ``games`` counts the slots with at least one
    booking, ``players`` sums ``booked_count`` and ``spots_free`` sums ``spots_left``. ``None``
    when no slot starts later today (also before any court exists).
    """
    upcoming = [
        (court, segment)
        for court in courts
        for segment in court.segments
        if segment.kind == "bookable" and segment.start > now
    ]
    if not upcoming:
        return None
    start = min(segment.start for _, segment in upcoming)
    slots = [
        StartingSoonSlotOut(
            venue_id=court.venue_id,
            venue_name=court.venue_name,
            sport_id=court.sport_id,
            sport_name=court.sport_name,
            end=segment.end,
            capacity=court.capacity,
            booked_count=court.booked_count(segment),
            spots_left=court.spots_left(segment),
        )
        for court, segment in upcoming
        if segment.start == start
    ]
    return StartingSoonOut(
        start=start,
        games=sum(1 for slot in slots if slot.booked_count > 0),
        players=sum(slot.booked_count for slot in slots),
        spots_free=sum(slot.spots_left for slot in slots),
        slots=slots,
    )


def spot_totals(
    courts: Sequence[CourtDay], now: datetime, settings: SettingsSnapshot
) -> tuple[int, int]:
    """``(spots_offered_today, spots_free_today)``.

    Offered: capacity x open (not blocked) slots of the whole day, past ones included
    (``app.services.slots.spots_offered``). Free: ``spots_left`` summed over the open slots that
    are not past yet (Rule 3: still bookable while ``walk_in_cutoff_mins`` remain).
    """
    offered = 0
    free = 0
    for court in courts:
        offered += spots_offered(court.segments, court.capacity)
        free += sum(
            court.spots_left(segment)
            for segment in court.segments
            if segment.kind == "bookable" and not is_past(segment, now, settings)
        )
    return offered, free


def group_upcoming_blocks(rows: Iterable[UpcomingBlock]) -> list[list[UpcomingBlock]]:
    """Rows with the same ``block_date``, start, end and reason become one item (a block saved
    on several courts), in the order of their first row (the repository orders by start)."""
    groups: dict[tuple[date, datetime, datetime, str], list[UpcomingBlock]] = {}
    for row in rows:
        key = (row.block_date, row.start_time, row.end_time, row.reason)
        groups.setdefault(key, []).append(row)
    return list(groups.values())


def upcoming_block_item(
    rows: Sequence[UpcomingBlock], cancelled: Mapping[uuid.UUID, frozenset[uuid.UUID]]
) -> UpcomingBlockOut:
    """One ``upcoming_blocks`` item from a group of rows.

    ``recurrence_group_id`` is the series all the rows share, else ``null``.
    ``students_notified`` counts each student once across the group's courts.
    """
    first = rows[0]
    series = {row.recurrence_group_id for row in rows}
    students: set[uuid.UUID] = set()
    for row in rows:
        students |= cancelled.get(row.id, frozenset())
    return UpcomingBlockOut(
        block_ids=[row.id for row in rows],
        recurrence_group_id=series.pop() if len(series) == 1 else None,
        block_date=first.block_date,
        start=to_ist(first.start_time),
        end=to_ist(first.end_time),
        reason=first.reason,
        venue_names=[
            COURT_LABEL.format(sport=row.sport_name, court=row.venue_name) for row in rows
        ],
        students_notified=len(students),
    )


def access_ending_last_day(today: date, reminder_days: int) -> date:
    """``today + expiry_reminder_days``, capped at the last representable date."""
    return today + timedelta(days=min(reminder_days, (date.max - today).days))


async def _ids_waiting(session: AsyncSession) -> IdsWaitingOut:
    queue = await users_repo.pending_queue(session)
    oldest = queue.oldest_waiting_since
    return IdsWaitingOut(
        count=queue.waiting_count,
        oldest_waiting_since=to_ist(oldest) if oldest is not None else None,
    )


async def _upcoming_blocks(session: AsyncSession, now: datetime) -> UpcomingBlocksOut:
    rows = await blocks_repo.list_upcoming_with_courts(
        session, now=now, horizon=now + UPCOMING_BLOCK_WINDOW
    )
    groups = group_upcoming_blocks(rows)
    shown = groups[:UPCOMING_BLOCKS_SHOWN]
    cancelled = await blocks_repo.cancelled_students_by_block(
        session, [row.id for group in shown for row in group]
    )
    return UpcomingBlocksOut(
        count_next_7_days=len(groups),
        items=[upcoming_block_item(group, cancelled) for group in shown],
    )


async def get_staff_home(
    session: AsyncSession,
    *,
    settings: SystemSettings,
    permissions: frozenset[Permission],
    now: datetime,
) -> StaffHomeOut:
    """The staff Home for a caller holding ``permissions`` (``permissions_for(user, settings)``).

    ``now`` is the server's clock (``app.api.deps.get_now``); "today" is its IST date.
    """
    now = to_ist(now)
    today = now.date()
    snapshot = SettingsSnapshot.from_row(settings)

    courts = [
        (sport, venue)
        for sport, venues in await sports_repo.list_active_sports_with_venues(session)
        for venue in venues
    ]
    venue_ids = [venue.id for _, venue in courts]
    blocks: list[tuple[int, BlockSpan]] = []
    confirmed: list[DayBooking] = []
    if venue_ids:
        blocks = [
            (block.venue_id, BlockSpan.from_model(block))
            for block in await blocks_repo.list_for_day(session, venue_ids, today)
        ]
        confirmed = await bookings_repo.list_confirmed_for_venues_on_day(session, venue_ids, today)
    court_days = build_court_days(today, snapshot, courts, blocks, confirmed)
    offered, free = spot_totals(court_days, now, snapshot)

    counts = await bookings_repo.home_booking_counts(
        session, today=today, last_week=today - SAME_WEEKDAY_LAST_WEEK, now=now
    )
    access_ending = await users_repo.count_access_ending(
        session,
        first_day=today,
        last_day=access_ending_last_day(today, settings.expiry_reminder_days),
    )

    return StaffHomeOut(
        date=today,
        server_time=now,
        ids_waiting=(await _ids_waiting(session) if Permission.REVIEW_IDS in permissions else None),
        starting_soon=starting_soon(court_days, now),
        upcoming_blocks=(
            await _upcoming_blocks(session, now) if Permission.BLOCK_COURTS in permissions else None
        ),
        today=TodayNumbersOut(
            bookings_today=counts.bookings_today,
            bookings_same_weekday_last_week=counts.bookings_same_weekday_last_week,
            players_on_court_now=counts.players_on_court_now,
            courts_in_use_now=counts.courts_in_use_now,
            courts_active=len(courts),
            no_shows_today=counts.no_shows_today,
            cancellations_today=counts.cancellations_today,
            spots_offered_today=offered,
            spots_free_today=free,
            access_ending_soon=access_ending,
        ),
    )


__all__ = [
    "COURT_LABEL",
    "SAME_WEEKDAY_LAST_WEEK",
    "UPCOMING_BLOCKS_SHOWN",
    "UPCOMING_BLOCK_WINDOW",
    "CourtDay",
    "access_ending_last_day",
    "build_court_days",
    "get_staff_home",
    "group_upcoming_blocks",
    "spot_totals",
    "starting_soon",
    "upcoming_block_item",
]
