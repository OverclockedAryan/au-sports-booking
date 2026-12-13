"""``build_rosters`` and ``build_rosters_for_courts`` called directly on PostgreSQL (#55, #63).

``GET /admin/bookings/roster`` itself is in tests/integration/test_admin_roster_api.py. Clock:
Monday 2026-12-14 16:20 IST; default settings (08:00-20:00, 60-minute slots).
"""

from collections.abc import Iterator
from datetime import UTC, date, datetime, timedelta
from typing import Any

import pytest
from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import IST
from app.models.enums import BookingStatus, Role
from app.repositories import rosters as rosters_repo
from app.repositories.system_settings import get_system_settings
from app.services.roster import build_rosters, build_rosters_for_courts
from tests.conftest import FreezeTime
from tests.factories import (
    make_block,
    make_booking,
    make_settings,
    make_sport,
    make_staff,
    make_student,
    make_venue,
)

pytestmark = pytest.mark.db

NOW = datetime(2026, 12, 14, 16, 20, tzinfo=IST)
DAY = date(2026, 12, 14)


def at(h: int, m: int = 0, day: int = 14) -> datetime:
    return datetime(2026, 12, day, h, m, tzinfo=IST)


@pytest.fixture(autouse=True)
async def _setup(frozen_time: FreezeTime, db_session: AsyncSession) -> None:
    frozen_time(NOW)
    await make_settings(db_session)


@pytest.fixture
def statements(db_session: AsyncSession) -> Iterator[list[str]]:
    """Every SQL statement the session sends while the test runs."""
    sent: list[str] = []

    def count(_conn: Any, _cursor: Any, statement: str, *_args: Any) -> None:
        sent.append(statement)

    assert db_session.bind is not None
    raw = db_session.bind.sync_connection  # type: ignore[union-attr]
    event.listen(raw, "before_cursor_execute", count)
    try:
        yield sent
    finally:
        event.remove(raw, "before_cursor_execute", count)


async def test_every_segment_of_every_court_is_keyed_by_court_and_ist_start(
    db_session: AsyncSession,
) -> None:
    sport = await make_sport(db_session)
    first = await make_venue(db_session, sport, capacity=4)
    second = await make_venue(db_session, sport, capacity=1)
    await make_block(db_session, second, at(10, 15), at(10, 45), reason="Practice")

    rosters = await build_rosters(db_session, [second.id, first.id], DAY, NOW)

    first_keys = [start for venue_id, start in rosters if venue_id == first.id]
    second_keys = [start for venue_id, start in rosters if venue_id == second.id]
    assert first_keys == [at(h) for h in range(8, 20)]
    assert second_keys == [
        *(at(h) for h in range(8, 10)),
        at(10),
        at(10, 15),
        at(10, 45),
        *(at(h) for h in range(11, 20)),
    ]
    # Courts in the order asked for, each court's slots in time order.
    assert [venue_id for venue_id, _ in rosters] == [second.id] * 14 + [first.id] * 12
    assert all(start.utcoffset() == IST.utcoffset(start) for _, start in rosters)
    assert rosters[(second.id, at(10, 15))].block_reason == "Practice"
    assert rosters[(second.id, at(10, 15))].end == at(10, 45)
    assert rosters[(first.id, at(16))].is_now


async def test_duplicates_and_unknown_ids_are_dropped(db_session: AsyncSession) -> None:
    venue = await make_venue(db_session, capacity=2)

    rosters = await build_rosters(db_session, [venue.id, 999_999, venue.id], DAY, NOW)

    assert {venue_id for venue_id, _ in rosters} == {venue.id}
    assert len(rosters) == 12


async def test_no_courts_means_no_queries(db_session: AsyncSession, statements: list[str]) -> None:
    assert await build_rosters(db_session, [], DAY, NOW) == {}
    assert statements == []


async def test_unknown_courts_only_cost_one_query(
    db_session: AsyncSession, statements: list[str]
) -> None:
    assert await build_rosters(db_session, [999_998, 999_999], DAY, NOW) == {}
    assert len(statements) == 1


async def test_players_counts_and_order_per_slot(db_session: AsyncSession) -> None:
    venue = await make_venue(db_session, capacity=4)
    marker = await make_staff(db_session, role=Role.SUPER_ADMIN, full_name="Sonia Mehta")
    b2 = await make_booking(db_session, await make_student(db_session), venue, at(16), spot_no=2)
    b1 = await make_booking(db_session, await make_student(db_session), venue, at(16), spot_no=1)
    gone = await make_booking(
        db_session,
        await make_student(db_session),
        venue,
        at(16),
        status=BookingStatus.NO_SHOW,
        no_show_at=at(16, 11),
        no_show_by=marker.id,
    )
    await make_booking(
        db_session,
        await make_student(db_session),
        venue,
        at(16),
        status=BookingStatus.CANCELLED_BY_USER,
    )

    slot = (await build_rosters(db_session, [venue.id], DAY, NOW))[(venue.id, at(16))]

    assert [p.booking_id for p in slot.players] == [b1.id, b2.id, gone.id]
    assert (slot.booked_count, slot.spots_left, slot.no_show_count) == (2, 2, 1)
    assert slot.players[2].no_show_by_name == "Sonia Mehta"
    assert slot.players[2].no_show_at == at(16, 11)
    assert slot.server_time == NOW


async def test_a_lowered_capacity_never_gives_negative_spots(db_session: AsyncSession) -> None:
    venue = await make_venue(db_session, capacity=1)
    await make_booking(db_session, await make_student(db_session), venue, at(16), spot_no=1)
    await make_booking(db_session, await make_student(db_session), venue, at(16), spot_no=2)

    slot = (await build_rosters(db_session, [venue.id], DAY, NOW))[(venue.id, at(16))]

    assert (slot.capacity, slot.booked_count, slot.spots_left) == (1, 2, 0)


async def test_passed_settings_save_the_settings_query(
    db_session: AsyncSession, statements: list[str]
) -> None:
    venue = await make_venue(db_session, capacity=4)
    settings = await get_system_settings(db_session)
    statements.clear()

    with_settings = await build_rosters(db_session, [venue.id], DAY, NOW, settings=settings)
    assert len(statements) == 3
    statements.clear()
    loaded = await build_rosters(db_session, [venue.id], DAY, NOW)
    assert len(statements) == 4

    assert with_settings == loaded
    assert loaded[(venue.id, at(16))].no_show_allowed_from == at(16, 10)


async def test_statement_count_does_not_grow_with_courts_slots_or_bookings(
    db_session: AsyncSession, statements: list[str]
) -> None:
    sport = await make_sport(db_session)
    first = await make_venue(db_session, sport, capacity=4)
    statements.clear()
    await build_rosters(db_session, [first.id], DAY, NOW)
    small = len(statements)

    marker = await make_staff(db_session, role=Role.RECEPTION_ADMIN)
    venue_ids = [first.id]
    for index in range(6):
        other_sport = await make_sport(db_session, slot_duration_override=30 if index % 2 else None)
        venue = await make_venue(db_session, other_sport, capacity=4)
        venue_ids.append(venue.id)
        await make_block(db_session, venue, at(18), at(19), reason="Practice")
        for hour in range(8, 18):
            for _ in range(3):
                await make_booking(
                    db_session, await make_student(db_session), venue, at(hour), end=at(hour, 30)
                )
            await make_booking(
                db_session,
                await make_student(db_session),
                venue,
                at(hour),
                end=at(hour, 30),
                status=BookingStatus.NO_SHOW,
                no_show_by=marker.id,
            )
    statements.clear()
    rosters = await build_rosters(db_session, venue_ids, DAY, NOW)
    large = len(statements)

    assert len(rosters) > 100
    assert sum(len(slot.players) for slot in rosters.values()) == 6 * 10 * 4
    assert large == small == 4


async def test_any_iterable_of_ids_and_any_aware_now_are_accepted(
    db_session: AsyncSession,
) -> None:
    first = await make_venue(db_session, capacity=1)
    second = await make_venue(db_session, capacity=1)
    now_utc = NOW.astimezone(UTC)

    rosters = await build_rosters(db_session, (v for v in (second.id, first.id)), DAY, now_utc)

    assert [venue_id for venue_id, _ in rosters][::12] == [second.id, first.id]
    slot = rosters[(first.id, at(16))]
    assert slot.server_time == NOW
    assert slot.server_time.utcoffset() == timedelta(hours=5, minutes=30)
    assert (slot.is_now, slot.is_past) == (True, False)


async def test_it_only_reads_never_locks_or_writes(
    db_session: AsyncSession, statements: list[str]
) -> None:
    venue = await make_venue(db_session, capacity=4)
    await make_block(db_session, venue, at(9), at(10))
    await make_booking(db_session, await make_student(db_session), venue, at(16))
    statements.clear()

    await build_rosters(db_session, [venue.id], DAY, NOW)

    sent = [s.lstrip().upper() for s in statements]
    assert len(sent) == 4
    assert all(s.startswith("SELECT") for s in sent)
    assert not any("FOR UPDATE" in s or "FOR SHARE" in s or "FOR NO KEY" in s for s in sent)
    assert not db_session.new and not db_session.dirty


async def test_other_days_courts_and_blocks_stay_out(db_session: AsyncSession) -> None:
    sport = await make_sport(db_session)
    venue = await make_venue(db_session, sport, capacity=4)
    neighbour = await make_venue(db_session, sport, capacity=4)
    await make_block(db_session, venue, at(10, day=13), at(11, day=13), reason="Yesterday")
    await make_block(db_session, neighbour, at(10), at(11), reason="Neighbour")
    await make_booking(db_session, await make_student(db_session), venue, at(16, day=15))
    await make_booking(db_session, await make_student(db_session), neighbour, at(16))

    rosters = await build_rosters(db_session, [venue.id], DAY, NOW)

    assert len(rosters) == 12
    assert all(slot.block_reason is None and slot.players == [] for slot in rosters.values())
    assert all((slot.booked_count, slot.spots_left) == (0, 4) for slot in rosters.values())


async def test_a_long_past_date_uses_todays_slot_pattern(db_session: AsyncSession) -> None:
    venue = await make_venue(db_session, capacity=2)
    old = await make_booking(db_session, await make_student(db_session), venue, at(9, day=1))

    rosters = await build_rosters(db_session, [venue.id], date(2026, 12, 1), NOW)

    assert list(rosters) == [(venue.id, at(h, day=1)) for h in range(8, 20)]
    slot = rosters[(venue.id, at(9, day=1))]
    assert [p.booking_id for p in slot.players] == [old.id]
    assert all(s.is_past and not s.is_now for s in rosters.values())


async def test_preloaded_courts_give_the_same_rosters_without_the_courts_query(
    db_session: AsyncSession, statements: list[str]
) -> None:
    sport = await make_sport(db_session)
    first = await make_venue(db_session, sport, capacity=4)
    second = await make_venue(db_session, sport, capacity=1, is_active=False)
    await make_block(db_session, first, at(18), at(19), reason="Practice")
    await make_booking(db_session, await make_student(db_session), first, at(16))
    await make_booking(db_session, await make_student(db_session), second, at(9))
    settings = await get_system_settings(db_session)
    courts = await rosters_repo.list_courts(db_session, [second.id, first.id])
    statements.clear()

    preloaded = await build_rosters_for_courts(
        db_session, list(reversed(courts)), DAY, NOW, settings=settings
    )
    assert len(statements) == 2
    statements.clear()
    assert await build_rosters_for_courts(db_session, [], DAY, NOW) == {}
    assert statements == []

    by_ids = await build_rosters(db_session, [second.id, first.id], DAY, NOW, settings=settings)
    assert preloaded == by_ids
    # Courts in the order given: list_courts orders by id, reversed puts the second first.
    assert [venue_id for venue_id, _ in preloaded][:1] == [second.id]
