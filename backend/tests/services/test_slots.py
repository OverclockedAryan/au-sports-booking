"""Unit tests for the pure slot generator (no database); booking-engine.md section 1."""

import itertools
import random
from datetime import UTC, date, datetime, time, timedelta, timezone

import pytest

from app.api.deps import get_now
from app.core.time import IST
from app.models.admin_block import AdminBlock
from app.models.system_settings import SystemSettings
from app.services.slots import (
    BlockSpan,
    Segment,
    SettingsSnapshot,
    Window,
    build_day_segments,
    count_bookable,
    effective_slot_mins,
    find_bookable_segment,
    generate_windows,
    is_past,
    resolve_segments,
    spots_offered,
)

DAY = date(2026, 12, 14)
NAIVE = datetime(2026, 12, 14, 10)  # noqa: DTZ001


def at(h: int, m: int = 0, day: date = DAY) -> datetime:
    return datetime.combine(day, time(h, m), tzinfo=IST)


def snap(
    opening: time = time(8, 0),
    closing: time = time(20, 0),
    slot: int = 60,
    cutoff: int = 15,
) -> SettingsSnapshot:
    return SettingsSnapshot(opening, closing, slot, cutoff)


def block(sh: int, sm: int, eh: int, em: int, reason: str = "WSP", created: int = 0) -> BlockSpan:
    return BlockSpan(at(sh, sm), at(eh, em), reason, at(1) + timedelta(minutes=created))


def pairs(items: list[Window] | list[Segment]) -> list[tuple[str, str]]:
    return [(i.start.strftime("%H:%M"), i.end.strftime("%H:%M")) for i in items]


class _Sport:
    def __init__(self, override: int | None) -> None:
        self.slot_duration_override = override


# --- windows ---------------------------------------------------------------------------------


def test_full_day_gives_twelve_hour_windows() -> None:
    windows = generate_windows(DAY, snap())
    assert len(windows) == 12
    assert pairs(windows)[0] == ("08:00", "09:00")
    assert pairs(windows)[-1] == ("19:00", "20:00")
    assert all(w.start.tzinfo is IST for w in windows)


def test_short_last_window_kept_when_at_least_cutoff() -> None:
    windows = generate_windows(DAY, snap(opening=time(8, 10)))
    assert len(windows) == 12
    assert pairs(windows)[-2:] == [("18:10", "19:10"), ("19:10", "20:00")]
    assert windows[-1].minutes == 50


def test_leftover_below_cutoff_is_dropped() -> None:
    windows = generate_windows(DAY, snap(closing=time(20, 5)))
    assert len(windows) == 12
    assert pairs(windows)[-1] == ("19:00", "20:00")


@pytest.mark.parametrize(("leftover", "kept"), [(14, False), (15, True), (16, True), (0, False)])
def test_leftover_boundary(leftover: int, kept: bool) -> None:
    closing = (datetime.combine(DAY, time(20, 0)) + timedelta(minutes=leftover)).time()
    windows = generate_windows(DAY, snap(closing=closing))
    assert len(windows) == 12 + (1 if kept else 0)


def test_zero_cutoff_never_adds_empty_window() -> None:
    assert len(generate_windows(DAY, snap(cutoff=0))) == 12
    assert len(generate_windows(DAY, snap(closing=time(20, 1), cutoff=0))) == 13


def test_sport_override_changes_length() -> None:
    settings = snap()
    assert effective_slot_mins(settings, _Sport(90)) == 90
    assert effective_slot_mins(settings, _Sport(None)) == 60
    assert effective_slot_mins(settings, None) == 60
    windows = generate_windows(DAY, settings, 90)
    # 720 = 8 * 90 exactly.
    assert len(windows) == 8
    assert pairs(windows)[1] == ("09:30", "11:00")


def test_slot_longer_than_day_gives_one_short_window() -> None:
    windows = generate_windows(DAY, snap(slot=900))
    assert pairs(windows) == [("08:00", "20:00")]
    assert generate_windows(DAY, snap(slot=900, closing=time(8, 10))) == []


def test_invalid_hours_rejected() -> None:
    with pytest.raises(ValueError, match="before"):
        generate_windows(DAY, snap(opening=time(20), closing=time(8)))
    with pytest.raises(ValueError, match="positive"):
        generate_windows(DAY, snap(slot=-5))


def test_midnight_edges() -> None:
    windows = generate_windows(DAY, snap(opening=time(0, 0), closing=time(23, 59), slot=60))
    assert windows[0].start == at(0)
    assert windows[-1].end == at(23, 59)
    assert all(w.start.date() == DAY for w in windows)
    assert windows[-1].minutes == 59
    # A day boundary crossed by arithmetic only, never by a window.
    nxt = generate_windows(DAY + timedelta(days=1), snap(opening=time(0), closing=time(1)))
    assert nxt[0].start == at(0, day=DAY + timedelta(days=1))


def test_no_dst_offset_is_constant_all_year() -> None:
    for month in range(1, 13):
        day = date(2026, month, 15)
        for w in generate_windows(day, snap()):
            assert w.start.utcoffset() == timedelta(hours=5, minutes=30)
            assert w.minutes == 60


# --- resolve ---------------------------------------------------------------------------------


def resolve(blocks: list[BlockSpan], settings: SettingsSnapshot | None = None) -> list[Segment]:
    settings = settings or snap()
    return build_day_segments(DAY, settings, None, blocks)


def window_segments(segs: list[Segment], hour: int) -> list[Segment]:
    return [s for s in segs if at(hour) <= s.start < at(hour + 1)]


def desc(segs: list[Segment]) -> list[tuple[str, str, str, str | None]]:
    return [
        (s.start.strftime("%H:%M"), s.end.strftime("%H:%M"), s.kind, s.block_reason) for s in segs
    ]


def test_no_blocks_keeps_windows() -> None:
    segs = resolve([])
    assert len(segs) == 12
    assert all(s.kind == "bookable" and s.block_reason is None for s in segs)


def test_block_spanning_windows() -> None:
    segs = resolve([block(8, 0, 9, 30)])
    assert desc(segs[:3]) == [
        ("08:00", "09:00", "blocked", "WSP"),
        ("09:00", "09:30", "blocked", "WSP"),
        ("09:30", "10:00", "bookable", None),
    ]
    assert segs[2].minutes == 30


def test_mid_window_block_splits() -> None:
    segs = window_segments(resolve([block(16, 15, 16, 45)]), 16)
    assert desc(segs) == [
        ("16:00", "16:15", "bookable", None),
        ("16:15", "16:45", "blocked", "WSP"),
        ("16:45", "17:00", "bookable", None),
    ]


def test_short_remainder_absorbed_at_end() -> None:
    segs = window_segments(resolve([block(16, 0, 16, 50)]), 16)
    assert desc(segs) == [("16:00", "17:00", "blocked", "WSP")]


def test_short_remainder_absorbed_at_start() -> None:
    segs = window_segments(resolve([block(16, 10, 17, 0, "Cup")]), 16)
    assert desc(segs) == [("16:00", "17:00", "blocked", "Cup")]


def test_short_gap_between_blocks_merges_all() -> None:
    segs = window_segments(resolve([block(16, 0, 16, 25, "A"), block(16, 35, 17, 0, "B")]), 16)
    assert desc(segs) == [("16:00", "17:00", "blocked", "A")]


def test_long_gap_between_blocks_stays_bookable() -> None:
    segs = window_segments(resolve([block(16, 0, 16, 15, "A"), block(16, 45, 17, 0, "B")]), 16)
    assert desc(segs) == [
        ("16:00", "16:15", "blocked", "A"),
        ("16:15", "16:45", "bookable", None),
        ("16:45", "17:00", "blocked", "B"),
    ]


def test_remainder_exactly_cutoff_stays_bookable() -> None:
    segs = window_segments(resolve([block(16, 0, 16, 45)]), 16)
    assert desc(segs) == [
        ("16:00", "16:45", "blocked", "WSP"),
        ("16:45", "17:00", "bookable", None),
    ]


def test_touching_blocks_merge_with_earlier_reason() -> None:
    segs = window_segments(
        resolve([block(16, 30, 17, 0, "WSP"), block(16, 0, 16, 30, "Practice")]), 16
    )
    assert desc(segs) == [("16:00", "17:00", "blocked", "Practice")]


def test_overlapping_blocks_union_and_tie_uses_created_at() -> None:
    a = block(16, 0, 16, 40, "Late", created=5)
    b = block(16, 0, 17, 0, "Early", created=1)
    assert desc(window_segments(resolve([a, b]), 16)) == [("16:00", "17:00", "blocked", "Early")]


def test_blocks_outside_window_or_touching_edge_ignored() -> None:
    segs = resolve([block(7, 0, 8, 0), block(20, 0, 21, 0)])
    assert all(s.kind == "bookable" for s in segs)


def test_timestamptz_blocks_converted_to_ist() -> None:
    utc_block = BlockSpan(
        at(16, 0).astimezone(UTC), at(17, 0).astimezone(UTC), "UTC", at(1).astimezone(UTC)
    )
    seg = window_segments(resolve([utc_block]), 16)[0]
    assert seg.start.tzinfo is IST and seg.start == at(16)
    assert seg.kind == "blocked"


def test_block_validation() -> None:
    with pytest.raises(ValueError, match="before"):
        BlockSpan(at(10), at(10), "x", at(1))
    with pytest.raises(ValueError, match="Naive"):
        BlockSpan(NAIVE, at(11), "x", at(1))


def test_short_final_window_with_block() -> None:
    settings = snap(opening=time(8, 10))
    segs = build_day_segments(DAY, settings, None, [block(19, 10, 19, 40)])
    last = [s for s in segs if s.start >= at(19, 10)]
    assert desc(last) == [
        ("19:10", "19:40", "blocked", "WSP"),
        ("19:40", "20:00", "bookable", None),
    ]


# --- find / past / counts --------------------------------------------------------------------


def test_find_bookable_segment() -> None:
    segs = resolve([block(17, 0, 18, 0)])
    assert find_bookable_segment(segs, at(16), at(17)) is not None
    assert find_bookable_segment(segs, at(16), at(18)) is None
    assert find_bookable_segment(segs, at(16, 5), at(17, 5)) is None
    assert find_bookable_segment(segs, at(17), at(18)) is None
    assert find_bookable_segment(segs, at(16).astimezone(UTC), at(17).astimezone(UTC)) is not None
    with pytest.raises(ValueError, match="aware"):
        find_bookable_segment(segs, NAIVE, at(17))


def test_is_past_boundary() -> None:
    settings = snap()
    seg = Segment(at(16), at(17), "bookable")
    assert not is_past(seg, at(16, 45), settings)  # exactly 15:00 left
    assert is_past(seg, at(16, 45) + timedelta(seconds=1), settings)  # 14:59 left
    assert not is_past(seg, at(8), settings)
    with pytest.raises(ValueError, match="aware"):
        is_past(seg, NAIVE, settings)


def test_counts() -> None:
    segs = resolve([block(8, 0, 10, 0)])
    assert count_bookable(segs) == 10
    assert spots_offered(segs, 1) == 10
    assert spots_offered(segs, 4) == 40
    with pytest.raises(ValueError, match="capacity"):
        spots_offered(segs, 0)


def test_get_now_is_aware_ist() -> None:
    assert get_now().utcoffset() == timedelta(hours=5, minutes=30)


# --- property-style --------------------------------------------------------------------------


@pytest.mark.parametrize("seed", range(40))
def test_random_invariants(seed: int) -> None:
    rng = random.Random(seed)  # noqa: S311
    opening = time(rng.randint(0, 10), rng.choice([0, 5, 10, 15, 30, 45]))
    closing = time(rng.randint(12, 23), rng.choice([0, 5, 10, 15, 30, 45, 59]))
    settings = SettingsSnapshot(
        opening, closing, rng.choice([30, 45, 60, 90, 120]), rng.choice([0, 5, 15, 30])
    )
    windows = generate_windows(DAY, settings)
    blocks: list[BlockSpan] = []
    cursor = datetime.combine(DAY, opening, tzinfo=IST)
    end_of_day = datetime.combine(DAY, closing, tzinfo=IST)
    while cursor < end_of_day and len(blocks) < 6:
        start = cursor + timedelta(minutes=15 * rng.randint(0, 8))
        stop = start + timedelta(minutes=15 * rng.randint(1, 8))
        if start >= end_of_day:
            break
        blocks.append(BlockSpan(start, stop, f"r{len(blocks)}", at(1)))
        cursor = stop + timedelta(minutes=15 * rng.randint(0, 2))

    segs = resolve_segments(windows, blocks, settings)

    assert segs == sorted(segs, key=lambda s: s.start)
    for a, b in itertools.pairwise(segs):
        assert a.end <= b.start
    for s in segs:
        assert s.start < s.end
        assert any(w.start <= s.start and s.end <= w.end for w in windows)
        assert (s.kind == "blocked") == (s.block_reason is not None)
        if s.kind == "bookable":
            assert not any(b.start < s.end and b.end > s.start for b in blocks)
    # Coverage: segments tile every window exactly, so they cover [opening, closing) minus the
    # dropped leftover.
    for w in windows:
        inside = [s for s in segs if w.start <= s.start and s.end <= w.end]
        assert inside[0].start == w.start and inside[-1].end == w.end
        for a, b in itertools.pairwise(inside):
            assert a.end == b.start
            assert not (a.kind == "blocked" and b.kind == "blocked")
    if windows:
        assert windows[0].start == datetime.combine(DAY, opening, tzinfo=IST)
        dropped = end_of_day - windows[-1].end
        assert dropped < timedelta(minutes=settings.walk_in_cutoff_mins) or dropped == timedelta(0)


# --- loading from rows -----------------------------------------------------------------------


def test_settings_snapshot_copies_the_slot_values_from_the_row() -> None:
    row = SystemSettings(
        id=1,
        opening_time=time(8, 10),
        closing_time=time(19, 58),
        slot_duration_mins=45,
        walk_in_cutoff_mins=20,
        default_daily_quota=3,
    )

    assert SettingsSnapshot.from_row(row) == SettingsSnapshot(time(8, 10), time(19, 58), 45, 20)


def test_block_span_from_model_converts_timestamptz_to_ist() -> None:
    row = AdminBlock(
        venue_id=1,
        block_date=DAY,
        # 2026-12-13 in UTC, but 00:00-01:00 of 2026-12-14 in IST.
        start_time=datetime(2026, 12, 13, 18, 30, tzinfo=UTC),
        end_time=datetime(2026, 12, 13, 19, 30, tzinfo=UTC),
        reason="Cleaning",
        created_at=datetime(2026, 12, 1, tzinfo=UTC),
    )

    span = BlockSpan.from_model(row)

    assert (span.start, span.end) == (at(0), at(1))
    assert span.start.tzinfo is IST and span.created_at.tzinfo is IST
    assert span.reason == "Cleaning"
    segs = build_day_segments(DAY, snap(opening=time(0), closing=time(3)), None, [span])
    assert desc(segs) == [
        ("00:00", "01:00", "blocked", "Cleaning"),
        ("01:00", "02:00", "bookable", None),
        ("02:00", "03:00", "bookable", None),
    ]


# --- attacks: hours, lengths and cut-offs ----------------------------------------------------


def test_odd_hours_and_slot_length_that_do_not_divide() -> None:
    # 08:07-19:58 is 711 minutes: 15 windows of 45 and a 36-minute leftover (>= 15, kept).
    windows = generate_windows(DAY, snap(opening=time(8, 7), closing=time(19, 58), slot=45))

    assert len(windows) == 16
    assert pairs(windows)[:2] == [("08:07", "08:52"), ("08:52", "09:37")]
    assert pairs(windows)[-1] == ("19:22", "19:58")
    assert windows[-1].minutes == 36
    for a, b in itertools.pairwise(windows):
        assert a.end == b.start


def test_tiny_day_gives_one_window_or_none() -> None:
    assert pairs(generate_windows(DAY, snap(opening=time(0), closing=time(0, 15)))) == [
        ("00:00", "00:15")
    ]
    assert generate_windows(DAY, snap(opening=time(0), closing=time(0, 15), cutoff=16)) == []
    assert generate_windows(DAY, snap(opening=time(23, 58), closing=time(23, 59), cutoff=0)) == [
        Window(at(23, 58), at(23, 59))
    ]


def test_window_never_spills_into_the_next_date() -> None:
    new_year = date(2026, 12, 31)
    windows = generate_windows(new_year, snap(opening=time(22, 30), closing=time(23, 59), slot=60))

    assert [w.start.date() for w in windows] == [new_year, new_year]
    assert windows[-1].end == datetime(2026, 12, 31, 23, 59, tzinfo=IST)


@pytest.mark.parametrize("slot", [0, -1, -60])
def test_zero_or_negative_slot_length_is_rejected(slot: int) -> None:
    with pytest.raises(ValueError, match="positive"):
        generate_windows(DAY, snap(slot=slot))
    if slot < 0:
        with pytest.raises(ValueError, match="positive"):
            generate_windows(DAY, snap(), slot)


def test_zero_override_means_no_override() -> None:
    # The column forbids 0 (ck_sports_slot_duration_override_positive); `or` treats it as unset.
    assert effective_slot_mins(snap(slot=45), _Sport(0)) == 45


def test_equal_opening_and_closing_is_rejected() -> None:
    with pytest.raises(ValueError, match="before"):
        generate_windows(DAY, snap(opening=time(8), closing=time(8)))


def test_cutoff_longer_than_the_slot() -> None:
    # 30-minute slots with a 45-minute walk-in cutoff: whole windows stay bookable (they can be
    # booked ahead), a 20-minute leftover is dropped and any remainder next to a block is absorbed.
    settings = snap(closing=time(20, 20), slot=30, cutoff=45)
    windows = generate_windows(DAY, settings)
    assert len(windows) == 24
    assert pairs(windows)[-1] == ("19:30", "20:00")

    segs = build_day_segments(DAY, settings, None, [block(16, 0, 16, 15)])
    assert desc([s for s in segs if at(16) <= s.start < at(16, 30)]) == [
        ("16:00", "16:30", "blocked", "WSP")
    ]
    assert all(s.kind == "bookable" for s in segs if s.start != at(16))


def test_zero_cutoff_keeps_a_one_minute_remainder_bookable() -> None:
    segs = window_segments(resolve([block(16, 0, 16, 59)], snap(cutoff=0)), 16)
    assert desc(segs) == [
        ("16:00", "16:59", "blocked", "WSP"),
        ("16:59", "17:00", "bookable", None),
    ]


# --- attacks: blocks -------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("start", "end"),
    [(at(10), at(10)), (at(11), at(10)), (at(10), at(10) - timedelta(microseconds=1))],
)
def test_zero_length_or_inverted_block_is_rejected(start: datetime, end: datetime) -> None:
    with pytest.raises(ValueError, match="before"):
        BlockSpan(start, end, "x", at(1))


def test_naive_end_or_created_at_is_rejected() -> None:
    with pytest.raises(ValueError, match="Naive"):
        BlockSpan(at(10), NAIVE, "x", at(1))
    with pytest.raises(ValueError, match="Naive"):
        BlockSpan(at(9), at(11), "x", NAIVE)


def test_nested_block_uses_the_outer_reason() -> None:
    segs = window_segments(
        resolve([block(16, 15, 16, 30, "Inner", created=0), block(16, 0, 17, 0, "Outer", 9)]), 16
    )
    assert desc(segs) == [("16:00", "17:00", "blocked", "Outer")]


def test_chain_of_overlapping_blocks_is_one_union() -> None:
    blocks = [block(16, 20, 16, 40, "B"), block(16, 30, 16, 45, "C"), block(16, 15, 16, 25, "A")]
    segs = window_segments(resolve(blocks), 16)
    assert desc(segs) == [
        ("16:00", "16:15", "bookable", None),
        ("16:15", "16:45", "blocked", "A"),
        ("16:45", "17:00", "bookable", None),
    ]


def test_block_over_the_whole_day_and_beyond_leaves_nothing_bookable() -> None:
    allday = BlockSpan(at(0) - timedelta(days=1), at(0) + timedelta(days=2), "Closed", at(1))
    segs = resolve([allday])
    assert len(segs) == 12
    assert {(s.kind, s.block_reason) for s in segs} == {("blocked", "Closed")}
    assert count_bookable(segs) == 0
    assert spots_offered(segs, 4) == 0


def test_block_across_ist_midnight_only_covers_its_part_of_the_day() -> None:
    settings = snap(opening=time(0), closing=time(3))
    overnight = BlockSpan(at(23, day=DAY - timedelta(days=1)), at(1, 30), "Overnight", at(1))
    assert desc(build_day_segments(DAY, settings, None, [overnight])) == [
        ("00:00", "01:00", "blocked", "Overnight"),
        ("01:00", "01:30", "blocked", "Overnight"),
        ("01:30", "02:00", "bookable", None),
        ("02:00", "03:00", "bookable", None),
    ]


def test_blocks_of_other_dates_are_ignored() -> None:
    other_days = [
        BlockSpan(
            at(16, day=DAY - timedelta(days=1)), at(17, day=DAY - timedelta(days=1)), "Y", at(1)
        ),
        BlockSpan(
            at(16, day=DAY + timedelta(days=1)), at(17, day=DAY + timedelta(days=1)), "T", at(1)
        ),
    ]
    assert count_bookable(resolve(other_days)) == 12


def test_blocks_outside_the_hours_are_clipped() -> None:
    segs = resolve([block(6, 0, 8, 30, "Early"), block(19, 30, 22, 0, "Late")])
    assert desc(segs[:2]) == [
        ("08:00", "08:30", "blocked", "Early"),
        ("08:30", "09:00", "bookable", None),
    ]
    assert desc(segs[-2:]) == [
        ("19:00", "19:30", "bookable", None),
        ("19:30", "20:00", "blocked", "Late"),
    ]


def test_block_input_order_does_not_matter() -> None:
    blocks = [block(9, 0, 9, 30, "A"), block(9, 30, 10, 15, "B", 1), block(12, 15, 12, 45, "C")]
    expected = resolve(blocks)
    for perm in itertools.permutations(blocks):
        assert resolve(list(perm)) == expected


# --- attacks: find / past --------------------------------------------------------------------


def test_find_bookable_segment_needs_the_exact_instant() -> None:
    segs = resolve([])
    tiny = timedelta(microseconds=1)
    assert find_bookable_segment(segs, at(16) + tiny, at(17)) is None
    assert find_bookable_segment(segs, at(16), at(17) - tiny) is None
    assert find_bookable_segment(segs, at(17), at(16)) is None
    assert find_bookable_segment(segs, at(16), at(16)) is None
    # Same instants written in another offset (UTC+05:45) still match.
    nepal = timezone(timedelta(hours=5, minutes=45))
    assert find_bookable_segment(segs, at(16).astimezone(nepal), at(17).astimezone(nepal))
    with pytest.raises(ValueError, match="aware"):
        find_bookable_segment(segs, at(16), NAIVE)


def test_find_bookable_segment_finds_a_sub_slot_and_the_short_final_slot() -> None:
    segs = build_day_segments(DAY, snap(opening=time(8, 10)), None, [block(16, 10, 16, 40)])
    assert find_bookable_segment(segs, at(16, 40), at(17, 10)) is not None
    assert find_bookable_segment(segs, at(15, 10), at(16, 10)) is not None
    assert find_bookable_segment(segs, at(16, 10), at(17, 10)) is None
    assert find_bookable_segment(segs, at(19, 10), at(20)) is not None
    assert find_bookable_segment(segs, at(19, 10), at(20, 10)) is None


def test_is_past_with_a_utc_clock_and_far_times() -> None:
    settings = snap()
    seg = Segment(at(16), at(17), "bookable")
    assert not is_past(seg, at(16, 45).astimezone(UTC), settings)
    assert is_past(seg, (at(16, 45) + timedelta(microseconds=1)).astimezone(UTC), settings)
    assert is_past(seg, at(17), settings)
    assert is_past(seg, at(17) + timedelta(days=3650), settings)
    assert not is_past(seg, at(16) - timedelta(days=3650), settings)


# --- property-style: overlapping and out-of-hours blocks -------------------------------------


@pytest.mark.parametrize("seed", range(60))
def test_random_invariants_with_overlapping_blocks(seed: int) -> None:
    rng = random.Random(1000 + seed)  # noqa: S311
    opening = time(rng.randint(0, 11), rng.randint(0, 59))
    closing = time(rng.randint(12, 23), rng.randint(0, 59))
    settings = SettingsSnapshot(
        opening, closing, rng.choice([15, 25, 30, 45, 60, 90, 120]), rng.choice([0, 5, 15, 30, 50])
    )
    day_start = datetime.combine(DAY, opening, tzinfo=IST)
    day_end = datetime.combine(DAY, closing, tzinfo=IST)
    blocks: list[BlockSpan] = []
    for n in range(rng.randint(0, 8)):
        # Any minute, overlaps allowed, some before opening or after closing (safeguard paths).
        start = day_start + timedelta(minutes=rng.randint(-120, 16 * 60))
        stop = start + timedelta(minutes=rng.randint(1, 240))
        blocks.append(BlockSpan(start, stop, f"r{n}", at(1) + timedelta(minutes=rng.randint(0, 3))))

    windows = generate_windows(DAY, settings)
    segs = resolve_segments(windows, blocks, settings)
    cutoff = timedelta(minutes=settings.walk_in_cutoff_mins)

    for w1, w2 in itertools.pairwise(windows):
        assert w1.end == w2.start
    if windows:
        assert windows[0].start == day_start
        assert timedelta(0) <= day_end - windows[-1].end < max(cutoff, timedelta(microseconds=1))
    assert [s.start for s in segs] == sorted(s.start for s in segs)
    for w in windows:
        inside = [s for s in segs if w.start <= s.start < w.end]
        assert inside[0].start == w.start and inside[-1].end == w.end
        for s1, s2 in itertools.pairwise(inside):
            assert s1.end == s2.start
            assert s1.kind != s2.kind  # blocked runs are merged, bookable pieces never touch
    for s in segs:
        assert s.start.tzinfo is IST and s.end.tzinfo is IST
        overlapping = [b for b in blocks if b.start < s.end and b.end > s.start]
        if s.kind == "bookable":
            assert not overlapping
            whole_window = any(w.start == s.start and w.end == s.end for w in windows)
            assert whole_window or s.end - s.start >= cutoff
        else:
            assert overlapping
            first = min(overlapping, key=lambda b: (b.start, b.created_at))
            assert s.block_reason == first.reason
