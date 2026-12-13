"""Races and end-to-end runs of the Super admin bootstrap and the break-glass CLI (#29).

These need committed transactions (``committed_db``), so they are marked ``slow``.
"""

import asyncio

import pytest
from sqlalchemy import func, select

import app.cli
from app.auth.google import GoogleIdentity
from app.cli import EXIT_OK, EXIT_REFUSED, main
from app.models.audit_log import AuditLog
from app.models.enums import AuditAction, Role, VerificationStatus
from app.models.user import User
from app.services.auth import sign_in_with_google
from tests.conftest import CommittedDb, db_test_url, make_test_config, run_concurrently
from tests.fake_google import au_identity

pytestmark = [pytest.mark.db, pytest.mark.slow]

BOSS = "boss.race@ahduni.edu.in"
PARALLEL_SIGN_INS = 5


class _BarrierVerifier:
    """Releases every caller at the same moment, so their inserts race."""

    def __init__(self, parties: int, identity: GoogleIdentity) -> None:
        self._barrier = asyncio.Barrier(parties)
        self._identity = identity

    async def verify(self, token: str) -> GoogleIdentity:
        await self._barrier.wait()
        return self._identity


async def _counts(committed_db: CommittedDb, email: str) -> tuple[int, list[str]]:
    async with committed_db.session() as session:
        users = (
            await session.execute(select(func.count()).select_from(User).where(User.email == email))
        ).scalar_one()
        actions = list((await session.execute(select(AuditLog.action_type))).scalars())
    return users, actions


async def test_parallel_first_sign_ins_of_a_bootstrap_email_write_one_row_and_one_audit(
    committed_db: CommittedDb,
) -> None:
    """A double click on the Google button: one super_admin row, one STAFF_BOOTSTRAPPED row."""
    verifier = _BarrierVerifier(PARALLEL_SIGN_INS, au_identity(email=BOSS.upper()))

    async def _sign_in() -> User:
        async with committed_db.session() as session:
            return await sign_in_with_google(session, verifier, "token", [BOSS])

    results = await run_concurrently(*(_sign_in() for _ in range(PARALLEL_SIGN_INS)))

    users = [result for result in results if isinstance(result, User)]
    assert len(users) == PARALLEL_SIGN_INS, results
    assert {user.id for user in users} == {users[0].id}
    assert {(user.role, user.verification_status) for user in users} == {
        (Role.SUPER_ADMIN, VerificationStatus.APPROVED)
    }
    assert await _counts(committed_db, BOSS) == (1, [AuditAction.STAFF_BOOTSTRAPPED.value])


async def test_the_cli_entry_point_grants_and_audits_end_to_end(
    committed_db: CommittedDb,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
) -> None:
    """``python -m app.cli grant-super-admin``: its own engine, a real commit, exit code 0."""
    monkeypatch.setattr(app.cli, "get_config", lambda: make_test_config(DATABASE_URL=db_test_url()))

    # main() runs its own event loop, so it runs in a thread here.
    code = await asyncio.to_thread(main, ["grant-super-admin", f"  {BOSS.upper()} "])

    assert code == EXIT_OK
    assert f"Created {BOSS} as super_admin" in capsys.readouterr().out
    async with committed_db.session() as session:
        user = (await session.execute(select(User).where(User.email == BOSS))).scalar_one()
    assert (user.role, user.verification_status, user.verified_until) == (
        Role.SUPER_ADMIN,
        VerificationStatus.APPROVED,
        None,
    )
    assert await _counts(committed_db, BOSS) == (1, [AuditAction.SUPER_ADMIN_GRANTED_CLI.value])


@pytest.mark.parametrize(
    "email",
    [
        pytest.param("boss@gmail.com", id="gmail"),
        pytest.param("boss\u200b@ahduni.edu.in", id="zero-width-space"),
        pytest.param("boss@ahduni.edu.in\x07", id="control-character"),
        pytest.param("b\u043ess@ahdun\u0456.edu.in", id="cyrillic-look-alike"),
    ],
)
async def test_the_cli_entry_point_refuses_a_non_au_email_and_writes_nothing(
    committed_db: CommittedDb,
    monkeypatch: pytest.MonkeyPatch,
    capsys: pytest.CaptureFixture[str],
    email: str,
) -> None:
    monkeypatch.setattr(app.cli, "get_config", lambda: make_test_config(DATABASE_URL=db_test_url()))

    code = await asyncio.to_thread(main, ["grant-super-admin", email])

    assert code == EXIT_REFUSED
    assert "Refused" in capsys.readouterr().err
    async with committed_db.session() as session:
        assert (await session.execute(select(func.count()).select_from(User))).scalar_one() == 0
        assert (await session.execute(select(func.count()).select_from(AuditLog))).scalar_one() == 0
