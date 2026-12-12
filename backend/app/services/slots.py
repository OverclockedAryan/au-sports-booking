"""Slot generation: a court's time windows for one date, computed on the fly, never stored.

This is the single source of truth for the slot grid, booking validation, the roster, the Today
board, Home and analytics (booking-engine.md section 1, business-rules.md Rules 1, 3 and 4). Every
function is pure: no database, no clock. Callers load ``SystemSettings``, the sport and the court's
``admin_blocks`` themselves and pass ``now`` in (``app.api.deps.get_now``).

Time zone: the venue runs on IST (``Asia/Kolkata``, UTC+05:30, no daylight saving time). Dates are
IST calendar dates, every datetime built here is aware and carries ``IST``, and ``TIMESTAMPTZ``
values (blocks) are converted to IST on the way in. Because IST has no DST there is no 23- or
25-hour day and no skipped or repeated wall-clock time; a window may end at ``24:00`` only as the
next date's ``00:00`` (``closing_time`` is a ``time`` and cannot be ``24:00``).

What #50 (``GET /slots``) and #51 (``POST /bookings``) call::

    settings = SettingsSnapshot.from_row(settings_row)
    segments = build_day_segments(booking_date, settings, sport.slot_duration_override, blocks)
    segments = [s for s in segments if not is_past(s, now, settings)]   # per-state logic
    segment = find_bookable_segment(segments, start_time, end_time)      # exact [start, end) match

Worked examples (opening-closing, slot length, walk-in cutoff 15 unless noted):

* ``08:00-20:00``, 60 min: 12 windows, ``08:00-09:00`` ... ``19:00-20:00``.
* ``08:10-20:00``, 60 min: 11 full windows and a short final window ``19:10-20:00`` (50 min).
* ``08:00-20:05``, 60 min: 12 windows; the 5-minute leftover is shorter than the cutoff, so dropped.
* A sport with ``slot_duration_override = 90`` gets 90-minute windows.
* Block ``08:00-09:30`` on 60-min windows: ``08:00-09:00`` blocked, ``09:00-09:30`` blocked,
  ``09:30-10:00`` bookable (30 min).
* Block ``16:15-16:45`` in ``16:00-17:00``: bookable ``16:00-16:15``, blocked ``16:15-16:45``,
  bookable ``16:45-17:00``.
* Block ``16:00-16:50``: the whole ``16:00-17:00`` window is blocked (the 10-minute remainder is
  absorbed, it never shows as a tiny bookable slot).
* Touching blocks ``16:00-16:30`` (Practice) and ``16:30-17:00`` (WSP): one blocked segment
  ``16:00-17:00`` with the reason of the block that starts first, Practice.
* ``is_past``: ``segment.end - now == 15:00`` is not past, ``14:59`` is.

V1 note (#61, 2026-12-12): every court has capacity 1, so ``spots_offered`` equals the slot count;
the capacity argument stays because the schema and ADR-008 keep shared spots.
"""

from collections.abc import Iterable, Sequence
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta
from typing import Literal, Protocol

from app.core.time import IST, to_ist
from app.models.system_settings import SystemSettings

SegmentKind = Literal["bookable", "blocked"]


class _HasSlotOverride(Protocol):
    """What the generator needs from a ``Sport`` (the model satisfies this)."""

    @property
    def slot_duration_override(self) -> int | None: ...


@dataclass(frozen=True)
class SettingsSnapshot:
    """The ``system_settings`` values slot generation reads, loaded once per request."""

    opening_time: time
    closing_time: time
    slot_duration_mins: int
    walk_in_cutoff_mins: int

    @classmethod
    def from_row(cls, row: SystemSettings) -> "SettingsSnapshot":
        """Copy the slot-related values out of the ``system_settings`` row."""
        return cls(
            opening_time=row.opening_time,
            closing_time=row.closing_time,
            slot_duration_mins=row.slot_duration_mins,
            walk_in_cutoff_mins=row.walk_in_cutoff_mins,
        )


@dataclass(frozen=True)
class Window:
    """One slot-length window ``[start, end)`` in IST, before blocks are subtracted."""

    start: datetime
    end: datetime

    @property
    def minutes(self) -> int:
        return int((self.end - self.start).total_seconds() // 60)


@dataclass(frozen=True)
class Segment:
    """A bookable or blocked ``[start, end)`` piece of one window, in IST."""

    start: datetime
    end: datetime
    kind: SegmentKind
    block_reason: str | None = None

    @property
    def minutes(self) -> int:
        return int((self.end - self.start).total_seconds() // 60)


@dataclass(frozen=True)
class BlockSpan:
    """One ``admin_blocks`` row reduced to what the generator needs; times are made IST.

    ``created_at`` only breaks ties between blocks that start together.
    """

    start: datetime
    end: datetime
    reason: str
    created_at: datetime

    def __post_init__(self) -> None:
        # Frozen dataclass: normalise through object.__setattr__. to_ist rejects naive values.
        object.__setattr__(self, "start", to_ist(self.start))
        object.__setattr__(self, "end", to_ist(self.end))
        object.__setattr__(self, "created_at", to_ist(self.created_at))
        if self.start >= self.end:
            raise ValueError("A block must start before it ends.")

    @classmethod
    def from_model(cls, block: "_BlockRow") -> "BlockSpan":
        return cls(block.start_time, block.end_time, block.reason, block.created_at)


class _BlockRow(Protocol):
    """What ``AdminBlock`` provides."""

    @property
    def start_time(self) -> datetime: ...
    @property
    def end_time(self) -> datetime: ...
    @property
    def reason(self) -> str: ...
    @property
    def created_at(self) -> datetime: ...


def effective_slot_mins(settings: SettingsSnapshot, sport: _HasSlotOverride | None) -> int:
    """The sport's ``slot_duration_override`` if set, else ``slot_duration_mins``."""
    return effective_slot_mins_for(settings, sport.slot_duration_override if sport else None)


def effective_slot_mins_for(settings: SettingsSnapshot, slot_duration_override: int | None) -> int:
    """Same as ``effective_slot_mins`` for a plain override value (``None`` = use the setting)."""
    mins = slot_duration_override or settings.slot_duration_mins
    if mins <= 0:
        raise ValueError("Slot length must be positive.")
    return mins


def generate_windows(
    day: date, settings: SettingsSnapshot, slot_duration_override: int | None = None
) -> list[Window]:
    """Partition ``[opening_time, closing_time)`` of ``day`` into windows from the opening time.

    A leftover of ``walk_in_cutoff_mins`` or more becomes one shorter final window; a shorter
    leftover is dropped. Returns ``[]`` when the hours give no window.
    """
    slot_mins = effective_slot_mins_for(settings, slot_duration_override)
    opening = datetime.combine(day, settings.opening_time, tzinfo=IST)
    closing = datetime.combine(day, settings.closing_time, tzinfo=IST)
    if opening >= closing:
        raise ValueError("opening_time must be before closing_time.")
    step = timedelta(minutes=slot_mins)
    total = closing - opening
    full, leftover = divmod(total, step)
    windows = [Window(opening + step * i, opening + step * (i + 1)) for i in range(full)]
    if leftover > timedelta(0) and leftover >= timedelta(minutes=settings.walk_in_cutoff_mins):
        windows.append(Window(closing - leftover, closing))
    return windows


@dataclass
class _Piece:
    start: datetime
    end: datetime
    blocked: bool
    reason: str | None  # None for an absorbed remainder until merged


def _merged_blocks(window: Window, blocks: Sequence[BlockSpan]) -> list[_Piece]:
    """The union of the blocks clipped to the window; touching blocks merge into one piece.

    A piece's reason is that of the block that starts first (tie: earliest ``created_at``).
    """
    overlapping = sorted(
        (b for b in blocks if b.start < window.end and b.end > window.start),
        key=lambda b: (b.start, b.created_at),
    )
    merged: list[_Piece] = []
    for block in overlapping:
        start = max(block.start, window.start)
        end = min(block.end, window.end)
        if merged and start <= merged[-1].end:
            merged[-1].end = max(merged[-1].end, end)
        else:
            merged.append(_Piece(start, end, True, block.reason))
    return merged


def _resolve_window(
    window: Window, blocks: Sequence[BlockSpan], cutoff: timedelta
) -> list[Segment]:
    blocked = _merged_blocks(window, blocks)
    if not blocked:
        return [Segment(window.start, window.end, "bookable")]

    pieces: list[_Piece] = []
    cursor = window.start
    for piece in [*blocked, _Piece(window.end, window.end, True, None)]:
        gap = piece.start - cursor
        if gap > timedelta(0):
            # A bookable remainder shorter than the cutoff is absorbed into the blocked side.
            pieces.append(_Piece(cursor, piece.start, gap < cutoff, None))
        if piece.end > piece.start:
            pieces.append(piece)
        cursor = piece.end

    # Merge consecutive blocked pieces; the reason is the first real block's.
    segments: list[Segment] = []
    run: list[_Piece] = []

    def flush() -> None:
        if run:
            reason = next((p.reason for p in run if p.reason is not None), None)
            segments.append(Segment(run[0].start, run[-1].end, "blocked", reason))
            run.clear()

    for piece in pieces:
        if piece.blocked:
            run.append(piece)
        else:
            flush()
            segments.append(Segment(piece.start, piece.end, "bookable"))
    flush()
    return segments


def resolve_segments(
    windows: Iterable[Window], blocks: Iterable[BlockSpan], settings: SettingsSnapshot
) -> list[Segment]:
    """Subtract one court's blocks from each window; segments come out in time order.

    A window yields 1 to 3 segments and a segment never crosses a window boundary. Blocks are
    assumed to be aligned already (#64) and are not re-aligned.
    """
    block_list = list(blocks)
    cutoff = timedelta(minutes=settings.walk_in_cutoff_mins)
    segments: list[Segment] = []
    for window in windows:
        segments.extend(_resolve_window(window, block_list, cutoff))
    return segments


def build_day_segments(
    day: date,
    settings: SettingsSnapshot,
    slot_duration_override: int | None,
    blocks: Iterable[BlockSpan],
) -> list[Segment]:
    """Windows of ``day`` with the court's blocks applied (for GET /slots and POST /bookings)."""
    return resolve_segments(
        generate_windows(day, settings, slot_duration_override), blocks, settings
    )


def find_bookable_segment(
    segments: Iterable[Segment], start: datetime, end: datetime
) -> Segment | None:
    """The bookable segment exactly equal to ``[start, end)``, else ``None``.

    Rejects arbitrary and multi-slot intervals and blocked segments (booking-engine.md section 2,
    step 5). ``start`` and ``end`` must be aware; any time zone is fine.
    """
    if start.tzinfo is None or end.tzinfo is None:
        raise ValueError("start and end must be timezone-aware.")
    for segment in segments:
        if segment.kind == "bookable" and segment.start == start and segment.end == end:
            return segment
    return None


def is_past(segment: Segment, now: datetime, settings: SettingsSnapshot) -> bool:
    """Rule 3: a segment is over once fewer than ``walk_in_cutoff_mins`` remain before its end."""
    if now.tzinfo is None:
        raise ValueError("now must be timezone-aware.")
    return segment.end - now < timedelta(minutes=settings.walk_in_cutoff_mins)


def count_bookable(segments: Iterable[Segment]) -> int:
    """Number of bookable segments (``total_sport_slots`` for one court)."""
    return sum(1 for s in segments if s.kind == "bookable")


def spots_offered(segments: Iterable[Segment], capacity: int) -> int:
    """Bookable segments times the court's capacity (``total_sport_spots`` for one court)."""
    if capacity < 1:
        raise ValueError("capacity must be at least 1.")
    return count_bookable(segments) * capacity


__all__ = [
    "BlockSpan",
    "Segment",
    "SegmentKind",
    "SettingsSnapshot",
    "Window",
    "build_day_segments",
    "count_bookable",
    "effective_slot_mins",
    "effective_slot_mins_for",
    "find_bookable_segment",
    "generate_windows",
    "is_past",
    "resolve_segments",
    "spots_offered",
]
