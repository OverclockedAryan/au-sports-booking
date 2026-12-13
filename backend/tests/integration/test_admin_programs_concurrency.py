"""Real-transaction races on ``/api/v1/admin/programs`` (#67).

``uq_programs_name`` only catches an exact duplicate, so "the same name" (``program_name_key``:
any case, Unicode form or spacing) is a read in the service, made safe by the programme-writes
advisory lock (``lock_program_names``).
"""

import asyncio
import contextlib
from collections.abc import AsyncIterator, Callable, Coroutine
from typing import Any

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import func, select, text, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.session import CSRF_COOKIE, SESSION_COOKIE, create_session_token, new_csrf_token
from app.core.config import AppConfig
from app.db.session import get_session
from app.main import create_app
from app.models import AuditLog, Program, User
from app.models.enums import Role
from app.repositories import programs as programs_repo
from app.schemas.programs import program_name_key
from tests.conftest import TEST_BASE_URL, TEST_COOKIE_DOMAIN, CommittedDb, run_concurrently
from tests.factories import make_program, make_settings, make_staff, make_student

pytestmark = [pytest.mark.db, pytest.mark.slow]

PATH = "/api/v1/admin/programs"
# How long the first request waits for the second to finish its own name check. With the lock
# the second cannot get there until the first commits, so the wait simply runs out.
RACE_WINDOW_SECONDS = 1.0


def _client_for(user: User, app: FastAPI) -> httpx.AsyncClient:
    config: AppConfig = app.state.config
    token, jti = create_session_token(user.id, config)
    csrf = new_csrf_token(jti, config)
    client = httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url=TEST_BASE_URL,
        headers={"Origin": config.CORS_ORIGINS[0], "X-CSRF-Token": csrf},
    )
    client.cookies.set(SESSION_COOKIE, token, domain=TEST_COOKIE_DOMAIN)
    client.cookies.set(CSRF_COOKIE, csrf, domain=TEST_COOKIE_DOMAIN)
    return client


def _app_on_committed_db(committed_db: CommittedDb, test_config: AppConfig) -> FastAPI:
    app = create_app(test_config)

    async def _session() -> AsyncIterator[Any]:
        async with committed_db.session() as session:
            yield session

    app.dependency_overrides[get_session] = _session
    return app


def _hold_after_name_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """Make each duplicate check wait, after reading, until the other request has read too.

    The check reads every programme (``list_all``) and compares ``program_name_key``. Without
    the lock both requests would read "no clash" and both insert; with it the second read only
    happens once the first request has committed.
    """
    original = programs_repo.list_all
    arrived = 0
    both_read = asyncio.Event()

    async def read_then_wait(session: AsyncSession) -> list[Program]:
        nonlocal arrived
        found = await original(session)
        arrived += 1
        if arrived == 2:
            both_read.set()
        with contextlib.suppress(TimeoutError):
            await asyncio.wait_for(both_read.wait(), timeout=RACE_WINDOW_SECONDS)
        return found

    monkeypatch.setattr(programs_repo, "list_all", read_then_wait)


async def _setup(committed_db: CommittedDb) -> tuple[User, User, Program]:
    async with committed_db.session() as setup:
        await make_settings(setup)
        first = await make_staff(setup, role=Role.SUPER_ADMIN)
        second = await make_staff(setup, role=Role.SUPER_ADMIN)
        mba = await make_program(setup, name="MBA")
        await setup.commit()
    return first, second, mba


async def _names_and_audits(committed_db: CommittedDb) -> tuple[list[str], int]:
    async with committed_db.session() as check:
        names = list((await check.scalars(select(Program.name).order_by(Program.name))).all())
        audits = await check.scalar(select(func.count()).select_from(AuditLog))
    return names, audits or 0


def _responses(outcomes: list[httpx.Response | BaseException]) -> list[httpx.Response]:
    for outcome in outcomes:
        assert isinstance(outcome, httpx.Response), f"Unexpected error: {outcome!r}"
    return [outcome for outcome in outcomes if isinstance(outcome, httpx.Response)]


@pytest.mark.parametrize(
    ("one", "other"),
    [("BTech", "btech"), ("B Tech", "\uff22\u00a0\uff34ECH\u200b")],  # case; fullwidth + NBSP
)
async def test_two_adds_of_the_same_name_in_different_case_give_one_201_and_one_409(
    committed_db: CommittedDb,
    test_config: AppConfig,
    monkeypatch: pytest.MonkeyPatch,
    one: str,
    other: str,
) -> None:
    first, second, _mba = await _setup(committed_db)
    app = _app_on_committed_db(committed_db, test_config)
    _hold_after_name_check(monkeypatch)

    async def add(caller: User, name: str) -> httpx.Response:
        async with _client_for(caller, app) as client:
            return await client.post(PATH, json={"name": name})

    resps = _responses(await run_concurrently(add(first, one), add(second, other)))

    assert sorted(r.status_code for r in resps) == [201, 409], [r.text for r in resps]
    loser = next(r for r in resps if r.status_code == 409)
    assert loser.json()["error_code"] == "DUPLICATE_RESOURCE"
    names, audits = await _names_and_audits(committed_db)
    assert sorted(program_name_key(name) for name in names) == [program_name_key(one), "mba"]
    assert audits == 1


async def test_a_rename_racing_an_add_of_the_same_name_lets_only_one_through(
    committed_db: CommittedDb, test_config: AppConfig, monkeypatch: pytest.MonkeyPatch
) -> None:
    first, second, mba = await _setup(committed_db)
    app = _app_on_committed_db(committed_db, test_config)
    _hold_after_name_check(monkeypatch)

    async def call(
        caller: User, send: Callable[[httpx.AsyncClient], Coroutine[Any, Any, httpx.Response]]
    ) -> httpx.Response:
        async with _client_for(caller, app) as client:
            return await send(client)

    resps = _responses(
        await run_concurrently(
            call(first, lambda c: c.patch(f"{PATH}/{mba.id}", json={"name": "IMBA"})),
            call(second, lambda c: c.post(PATH, json={"name": "imba"})),
        )
    )

    assert sorted(r.status_code for r in resps) in ([200, 409], [201, 409]), [r.text for r in resps]
    names, audits = await _names_and_audits(committed_db)
    assert len(names) == len({name.lower() for name in names})
    assert "imba" in {name.lower() for name in names}
    assert audits == 1


async def test_a_programme_being_changed_never_blocks_a_student_picking_it(
    committed_db: CommittedDb,
) -> None:
    """The row lock is ``FOR NO KEY UPDATE``: the foreign-key check of ``users.program_id``
    (``FOR KEY SHARE``) on onboarding or an ID-check correction does not wait for it."""
    async with committed_db.session() as setup:
        program = await make_program(setup, name="BTech")
        student = await make_student(setup, program=None, with_id_card=False)
        await setup.commit()

    async with committed_db.session() as admin, committed_db.session() as onboarding:
        await programs_repo.lock_program_names(admin)
        locked = await programs_repo.get_for_no_key_update(admin, program.id)
        assert locked is not None
        locked.is_active = False
        await admin.flush()

        await onboarding.execute(text("SET LOCAL lock_timeout = '2s'"))
        await onboarding.execute(
            update(User).where(User.id == student.id).values(program_id=program.id)
        )
        await onboarding.commit()
        await admin.commit()

    async with committed_db.session() as check:
        assert await check.scalar(select(User.program_id).where(User.id == student.id)) == (
            program.id
        )
        assert await check.scalar(select(Program.is_active).where(Program.id == program.id)) is (
            False
        )
