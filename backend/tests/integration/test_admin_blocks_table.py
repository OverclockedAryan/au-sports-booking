"""admin_blocks table: CHECKs, foreign keys, the overlap EXCLUDE constraint, indexes (#16)."""

import asyncio
import re
import uuid
from datetime import timedelta

import pytest
from alembic import command
from alembic.script import ScriptDirectory
from sqlalchemy import inspect, select, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession
from sqlalchemy.orm import selectinload

from app.db.errors import constraint_name
from app.models import AdminBlock
from tests.conftest import make_alembic_config
from tests.integration.admin_block_helpers import MONDAY, at, block, make_courts
from tests.integration.helpers import expect_violation

pytestmark = pytest.mark.db

NO_OVERLAP = "ex_admin_blocks_no_overlap"


async def _expect_overlap(session: AsyncSession, new_block: AdminBlock) -> None:
    """Assert that inserting ``new_block`` violates the EXCLUDE constraint with SQLSTATE 23P01."""
    with pytest.raises(IntegrityError) as excinfo:
        session.add(new_block)
        await session.flush()
    await session.rollback()
    assert constraint_name(excinfo.value) == NO_OVERLAP
    assert getattr(excinfo.value.orig, "sqlstate", None) == "23P01"


# --- CHECKs and foreign keys ----------------------------------------------------------------


@pytest.mark.parametrize(("start", "end"), [("16:00", "16:00"), ("17:00", "16:00")])
async def test_end_not_after_start_is_rejected(
    db_session: AsyncSession, start: str, end: str
) -> None:
    courts = await make_courts(db_session)

    async with expect_violation(db_session, "ck_admin_blocks_time_order"):
        db_session.add(block(courts, at(start), at(end)))


@pytest.mark.parametrize("reason", ["", "   "], ids=["empty", "spaces"])
async def test_blank_reason_is_rejected(db_session: AsyncSession, reason: str) -> None:
    courts = await make_courts(db_session)

    async with expect_violation(db_session, "ck_admin_blocks_reason_not_blank"):
        db_session.add(block(courts, at("16:00"), at("17:00"), reason=reason))


async def test_unknown_venue_is_rejected(db_session: AsyncSession) -> None:
    courts = await make_courts(db_session)
    orphan = block(courts, at("16:00"), at("17:00"))
    orphan.venue_id = 999_999

    async with expect_violation(db_session, "fk_admin_blocks_venue_id_venues"):
        db_session.add(orphan)


async def test_unknown_creator_is_rejected(db_session: AsyncSession) -> None:
    courts = await make_courts(db_session)
    orphan = block(courts, at("16:00"), at("17:00"))
    orphan.created_by = uuid.uuid4()

    async with expect_violation(db_session, "fk_admin_blocks_created_by_users"):
        db_session.add(orphan)


async def test_court_with_blocks_cannot_be_deleted(db_session: AsyncSession) -> None:
    courts = await make_courts(db_session)
    db_session.add(block(courts, at("16:00"), at("17:00")))
    await db_session.commit()

    async with expect_violation(db_session, "fk_admin_blocks_venue_id_venues"):
        await db_session.execute(
            text("DELETE FROM venues WHERE id = :id"), {"id": courts.venue_ids[0]}
        )


async def test_raw_insert_gets_id_and_created_at(db_session: AsyncSession) -> None:
    courts = await make_courts(db_session)
    await db_session.execute(
        text(
            "INSERT INTO admin_blocks (venue_id, block_date, start_time, end_time, reason, "
            "created_by) VALUES (:venue_id, :block_date, :start, :end, 'WSP', :admin_id)"
        ),
        {
            "venue_id": courts.venue_ids[0],
            "block_date": MONDAY,
            "start": at("08:00"),
            "end": at("09:30"),
            "admin_id": courts.admin_id,
        },
    )

    saved = (await db_session.execute(select(AdminBlock))).scalar_one()
    assert isinstance(saved.id, uuid.UUID)
    assert saved.created_at.tzinfo is not None
    assert saved.recurrence_group_id is None
    assert saved.start_time == at("08:00")


async def test_relationships(db_session: AsyncSession) -> None:
    courts = await make_courts(db_session)
    db_session.add(block(courts, at("16:00"), at("17:30"), reason="WSP"))
    await db_session.commit()
    db_session.expunge_all()

    saved = (
        await db_session.execute(
            select(AdminBlock).options(
                selectinload(AdminBlock.venue), selectinload(AdminBlock.creator)
            )
        )
    ).scalar_one()
    assert saved.venue.name == "Court 1"
    assert saved.creator.email == "sonia.mehta@ahduni.edu.in"


# --- Overlap EXCLUDE constraint -------------------------------------------------------------


@pytest.mark.parametrize(
    ("start", "end"),
    [
        ("17:00", "18:00"),  # overlaps the end
        ("15:30", "16:30"),  # overlaps the start
        ("16:30", "17:00"),  # inside
        ("15:00", "18:00"),  # around
        ("16:00", "17:30"),  # identical
    ],
)
async def test_overlapping_block_on_the_same_court_is_rejected(
    db_session: AsyncSession, start: str, end: str
) -> None:
    courts = await make_courts(db_session)
    db_session.add(block(courts, at("16:00"), at("17:30")))
    await db_session.commit()

    await _expect_overlap(db_session, block(courts, at(start), at(end), reason="WSP"))


async def test_same_times_on_another_court_are_accepted(db_session: AsyncSession) -> None:
    courts = await make_courts(db_session)
    db_session.add_all(
        [
            block(courts, at("16:00"), at("17:30"), court=0),
            block(courts, at("16:00"), at("17:30"), court=1),
        ]
    )
    await db_session.flush()


async def test_touching_blocks_are_accepted(db_session: AsyncSession) -> None:
    courts = await make_courts(db_session)
    db_session.add_all(
        [
            block(courts, at("16:00"), at("17:00")),
            block(courts, at("17:00"), at("18:00")),
            block(courts, at("15:00"), at("16:00")),
        ]
    )
    await db_session.flush()


async def test_same_times_on_another_date_are_accepted(db_session: AsyncSession) -> None:
    courts = await make_courts(db_session)
    tuesday = MONDAY + timedelta(days=1)
    db_session.add_all(
        [
            block(courts, at("16:00"), at("17:30")),
            block(courts, at("16:00", tuesday), at("17:30", tuesday)),
        ]
    )
    await db_session.flush()


async def test_shifting_a_whole_series_in_one_update(db_session: AsyncSession) -> None:
    """A time-only series edit runs as one UPDATE (database.md).

    Series rows are on different dates or courts, so the shifted rows never clash with each other
    or with their own old versions. This passes whatever the constraint's deferrability; the
    row-by-row (NOT DEFERRABLE) check is pinned by test_exclusion_constraint_definition.
    """
    courts = await make_courts(db_session)
    group = uuid.uuid4()
    days = [MONDAY + timedelta(days=offset) for offset in (0, 2, 4)]  # Mon, Wed, Fri
    db_session.add_all(
        [
            block(courts, at("16:00", day), at("17:30", day), court=court, group=group)
            for day in days
            for court in (0, 1)
        ]
    )
    await db_session.commit()

    await db_session.execute(
        text(
            "UPDATE admin_blocks SET start_time = start_time + interval '30 minutes', "
            "end_time = end_time + interval '30 minutes' WHERE recurrence_group_id = :group"
        ),
        {"group": group},
    )

    db_session.expunge_all()
    rows = (await db_session.execute(select(AdminBlock))).scalars().all()
    assert len(rows) == 6
    assert {(row.start_time, row.end_time) for row in rows} == {
        (at("16:30", day), at("18:00", day)) for day in days
    }


async def test_shifting_a_series_onto_another_block_is_rejected(
    db_session: AsyncSession,
) -> None:
    courts = await make_courts(db_session)
    group = uuid.uuid4()
    wednesday = MONDAY + timedelta(days=2)
    db_session.add_all(
        [
            block(courts, at("16:00"), at("17:30"), group=group),
            block(courts, at("16:00", wednesday), at("17:30", wednesday), group=group),
            block(courts, at("17:30", wednesday), at("18:30", wednesday), reason="Match"),
        ]
    )
    await db_session.commit()

    async with expect_violation(db_session, NO_OVERLAP):
        await db_session.execute(
            text(
                "UPDATE admin_blocks SET start_time = start_time + interval '30 minutes', "
                "end_time = end_time + interval '30 minutes' WHERE recurrence_group_id = :group"
            ),
            {"group": group},
        )


async def test_exclusion_constraint_definition(db_session: AsyncSession) -> None:
    rows = (
        await db_session.execute(
            text(
                "SELECT conname, condeferrable, condeferred, pg_get_constraintdef(oid) "
                "FROM pg_constraint "
                "WHERE conrelid = 'admin_blocks'::regclass AND contype = 'x'"
            )
        )
    ).all()

    assert len(rows) == 1
    name, deferrable, deferred, definition = rows[0]
    assert name == NO_OVERLAP
    assert deferrable is False
    assert deferred is False
    assert " ".join(definition.split()) == (
        "EXCLUDE USING gist (venue_id WITH =, tstzrange(start_time, end_time) WITH &&)"
    )


# --- Indexes and migration ------------------------------------------------------------------


def _normalize_indexdef(indexdef: str) -> str:
    return " ".join(indexdef.replace("(", " ").replace(")", " ").split())


@pytest.mark.parametrize(
    ("index", "expected_tail"),
    [
        ("idx_blocks_venue_date", "USING btree venue_id, block_date"),
        (
            "idx_blocks_recurrence_group",
            "USING btree recurrence_group_id WHERE recurrence_group_id IS NOT NULL",
        ),
    ],
)
async def test_indexes(db_session: AsyncSession, index: str, expected_tail: str) -> None:
    indexdef = (
        await db_session.execute(
            text("SELECT indexdef FROM pg_indexes WHERE schemaname = 'public' AND indexname = :n"),
            {"n": index},
        )
    ).scalar_one()

    # e.g. "CREATE INDEX idx_blocks_recurrence_group ON public.admin_blocks USING btree
    #       (recurrence_group_id) WHERE (recurrence_group_id IS NOT NULL)"
    normalized = _normalize_indexdef(indexdef)
    assert re.search(r" ON (public\.)?admin_blocks USING ", normalized)
    assert normalized.endswith(expected_tail)


async def test_downgrading_admin_blocks_drops_the_table(migrated_engine: AsyncEngine) -> None:
    cfg = make_alembic_config(migrated_engine.url.render_as_string(hide_password=False))
    revision = ScriptDirectory.from_config(cfg).get_revision("0006")
    assert revision is not None
    assert isinstance(revision.down_revision, str)

    try:
        await asyncio.to_thread(command.downgrade, cfg, revision.down_revision)
        async with migrated_engine.connect() as conn:
            tables = await conn.run_sync(
                lambda sync_conn: set(inspect(sync_conn).get_table_names())
            )
            btree_gist = (
                await conn.execute(text("SELECT 1 FROM pg_extension WHERE extname = 'btree_gist'"))
            ).scalar_one_or_none()
        assert "admin_blocks" not in tables
        assert {"users", "venues"} <= tables
        assert btree_gist == 1  # belongs to 0001
    finally:
        await asyncio.to_thread(command.upgrade, cfg, "head")
