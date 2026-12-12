"""app.repositories.admin_blocks against PostgreSQL: half-open overlap, filters, ordering (#16)."""

import uuid
from datetime import timedelta

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AdminBlock
from app.repositories import admin_blocks
from tests.integration.admin_block_helpers import MONDAY, at, block, make_courts

pytestmark = pytest.mark.db

TUESDAY = MONDAY + timedelta(days=1)


def _ids(blocks: list[AdminBlock]) -> list[uuid.UUID]:
    return [b.id for b in blocks]


# --- find_overlapping -----------------------------------------------------------------------


@pytest.mark.parametrize(
    ("start", "end", "overlaps"),
    [
        ("17:00", "18:00", True),  # the slot starts inside the 16:00-17:30 block
        ("15:00", "16:00", False),  # touches the block's start
        ("17:30", "18:30", False),  # touches the block's end
        ("15:30", "16:15", True),
        ("16:15", "17:00", True),  # inside
        ("15:00", "19:00", True),  # around
    ],
)
async def test_find_overlapping_is_half_open(
    db_session: AsyncSession, start: str, end: str, overlaps: bool
) -> None:
    courts = await make_courts(db_session)
    wsp = block(courts, at("16:00"), at("17:30"), reason="WSP")
    db_session.add(wsp)
    await db_session.flush()

    found = await admin_blocks.find_overlapping(db_session, courts.venue_ids, at(start), at(end))

    assert _ids(found) == ([wsp.id] if overlaps else [])


async def test_find_overlapping_filters_by_court(db_session: AsyncSession) -> None:
    courts = await make_courts(db_session, count=3)
    blocks = [block(courts, at("16:00"), at("17:30"), court=court) for court in (2, 0, 1)]
    db_session.add_all(blocks)
    await db_session.flush()
    court_3, court_1, court_2 = blocks
    first, second, third = courts.venue_ids

    async def overlapping(venue_ids: list[int]) -> list[uuid.UUID]:
        return _ids(
            await admin_blocks.find_overlapping(db_session, venue_ids, at("17:00"), at("18:00"))
        )

    assert await overlapping([first]) == [court_1.id]
    assert await overlapping([third, first]) == [court_1.id, court_3.id]
    assert await overlapping([first, second, third]) == [court_1.id, court_2.id, court_3.id]
    assert await overlapping([]) == []


async def test_find_overlapping_orders_by_court_then_start(db_session: AsyncSession) -> None:
    courts = await make_courts(db_session)
    late = block(courts, at("18:00"), at("19:00"))
    early = block(courts, at("08:00"), at("09:30"))
    other_court = block(courts, at("08:00"), at("09:30"), court=1)
    db_session.add_all([late, other_court, early])
    await db_session.flush()

    found = await admin_blocks.find_overlapping(
        db_session, courts.venue_ids, at("08:00"), at("20:00")
    )

    assert _ids(found) == [early.id, late.id, other_court.id]


async def test_find_overlapping_ignores_other_days(db_session: AsyncSession) -> None:
    courts = await make_courts(db_session)
    db_session.add(block(courts, at("16:00", TUESDAY), at("17:30", TUESDAY)))
    await db_session.flush()

    assert (
        await admin_blocks.find_overlapping(db_session, courts.venue_ids, at("16:00"), at("17:30"))
        == []
    )


async def test_find_overlapping_can_exclude_the_blocks_being_edited(
    db_session: AsyncSession,
) -> None:
    """An edit preview leaves out the edited block or series, so only real clashes remain."""
    courts = await make_courts(db_session, count=2)
    group = uuid.uuid4()
    wednesday = MONDAY + timedelta(days=2)
    edited = block(courts, at("16:00", wednesday), at("17:30", wednesday), group=group)
    sibling = block(courts, at("16:00", wednesday), at("17:30", wednesday), court=1, group=group)
    match = block(courts, at("17:30", wednesday), at("18:30", wednesday), reason="Match")
    db_session.add_all([edited, sibling, match])
    await db_session.flush()

    async def clashes(*exclude: uuid.UUID) -> list[uuid.UUID]:
        # The series moved to 16:30-18:00 on both courts.
        found = await admin_blocks.find_overlapping(
            db_session,
            courts.venue_ids,
            at("16:30", wednesday),
            at("18:00", wednesday),
            exclude_ids=exclude,
        )
        return _ids(found)

    assert await clashes() == [edited.id, match.id, sibling.id]
    assert await clashes(edited.id) == [match.id, sibling.id]
    assert await clashes(edited.id, sibling.id) == [match.id]
    assert await clashes(match.id, edited.id, sibling.id) == []


# --- list_for_day ---------------------------------------------------------------------------


async def test_list_for_day(db_session: AsyncSession) -> None:
    courts = await make_courts(db_session, count=3)
    afternoon = block(courts, at("16:00"), at("17:30"))
    morning = block(courts, at("08:00"), at("09:30"))
    court_2 = block(courts, at("08:00"), at("09:30"), court=1)
    db_session.add_all(
        [
            afternoon,
            court_2,
            morning,
            block(courts, at("08:00", TUESDAY), at("09:30", TUESDAY)),  # another day
            block(courts, at("08:00"), at("09:30"), court=2),  # a court not asked for
        ]
    )
    await db_session.flush()
    first, second, _third = courts.venue_ids

    found = await admin_blocks.list_for_day(db_session, [second, first], MONDAY)

    assert _ids(found) == [morning.id, afternoon.id, court_2.id]
    assert await admin_blocks.list_for_day(db_session, [], MONDAY) == []


# --- list_series ----------------------------------------------------------------------------


async def test_list_series_returns_the_group_ordered_by_date(db_session: AsyncSession) -> None:
    courts = await make_courts(db_session)
    group = uuid.uuid4()
    mon, wed, fri = (MONDAY + timedelta(days=offset) for offset in (0, 2, 4))
    # Inserted out of order, across two courts, next to a one-off block and another series.
    series = {
        (day, court): block(courts, at("16:00", day), at("17:30", day), court=court, group=group)
        for day in (fri, mon, wed)
        for court in (1, 0)
    }
    db_session.add_all(series.values())
    db_session.add_all(
        [
            block(courts, at("08:00"), at("09:30")),
            block(courts, at("08:00", TUESDAY), at("09:30", TUESDAY), group=uuid.uuid4()),
        ]
    )
    await db_session.flush()

    found = await admin_blocks.list_series(db_session, group)

    assert _ids(found) == [series[(day, court)].id for day in (mon, wed, fri) for court in (0, 1)]
    assert await admin_blocks.list_series(db_session, uuid.uuid4()) == []


async def test_list_series_breaks_ties_by_start_time(db_session: AsyncSession) -> None:
    """Two rows of one series on the same court and date come back by start time."""
    courts = await make_courts(db_session)
    group = uuid.uuid4()
    evening = block(courts, at("18:00"), at("19:00"), group=group)
    morning = block(courts, at("08:00"), at("09:30"), group=group)
    db_session.add_all([evening, morning])
    await db_session.flush()

    assert _ids(await admin_blocks.list_series(db_session, group)) == [morning.id, evening.id]
