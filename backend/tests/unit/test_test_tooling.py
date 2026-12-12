"""Guards and helpers in tests/conftest.py that need no database (#21)."""

import asyncio
from datetime import datetime, timedelta

import pytest
import time_machine
from sqlalchemy.engine import make_url

from app.core.time import IST, now_ist
from tests.conftest import FreezeTime, _require_test_database_name, run_concurrently

FROZEN = datetime(2026, 12, 11, 17, 5, tzinfo=IST)


@pytest.mark.parametrize(
    "url",
    [
        "postgresql+asyncpg://postgres:postgres@localhost:5432/au_sports",
        "postgresql+asyncpg://postgres:postgres@localhost:5432/au_sports_test_copy",
        "postgresql+asyncpg://postgres:postgres@localhost:5432/",
    ],
)
def test_databases_not_named_test_are_refused(url: str) -> None:
    with pytest.raises(pytest.fail.Exception, match="Refusing"):
        _require_test_database_name(url)
    with pytest.raises(pytest.fail.Exception, match="Refusing"):
        _require_test_database_name(make_url(url))


def test_test_databases_are_accepted() -> None:
    _require_test_database_name("postgresql+asyncpg://postgres:postgres@localhost:5432/au21_test")
    _require_test_database_name(make_url("postgresql+asyncpg://u:p@h/au_sports_test"))


async def test_run_concurrently_returns_results_and_exceptions_in_order() -> None:
    async def value(n: int) -> int:
        await asyncio.sleep(0.01 * (3 - n))
        return n

    async def failure() -> int:
        raise LookupError("lost the race")

    outcomes = await run_concurrently(value(1), failure(), value(2))

    assert outcomes[0] == 1
    assert isinstance(outcomes[1], LookupError)
    assert outcomes[2] == 2


async def test_run_concurrently_really_overlaps() -> None:
    barrier = asyncio.Barrier(3)

    async def meet() -> str:
        await barrier.wait()  # only returns once all three are waiting at the same time
        return "met"

    assert await run_concurrently(meet(), meet(), meet()) == ["met", "met", "met"]


async def test_run_concurrently_times_out_instead_of_hanging() -> None:
    async def forever() -> None:
        await asyncio.Event().wait()

    with pytest.raises(TimeoutError):
        await run_concurrently(forever(), time_limit=0.05)


@pytest.mark.parametrize("naive", ["2026-12-11T17:05:00", datetime(2026, 12, 11, 17, 5)])  # noqa: DTZ001
def test_frozen_time_refuses_naive_times(frozen_time: FreezeTime, naive: str | datetime) -> None:
    with pytest.raises(ValueError, match="timezone-aware"):
        frozen_time(naive)


def test_frozen_time_stops_at_the_end_of_the_test(frozen_time: FreezeTime) -> None:
    frozen_time(FROZEN)
    frozen_time(FROZEN + timedelta(hours=1))  # nested: stopped in reverse order afterwards

    assert now_ist() == FROZEN + timedelta(hours=1)


def test_time_is_real_in_the_next_test() -> None:
    assert not time_machine.escape_hatch.is_travelling()
