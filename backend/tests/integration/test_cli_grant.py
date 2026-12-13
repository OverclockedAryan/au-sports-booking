"""``python -m app.cli grant-super-admin`` end to end: its own engine, a real commit (#29)."""

import pytest
from pydantic import SecretStr
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError

from app import cli
from app.cli import EXIT_OK
from app.models import AuditLog, User
from app.models.enums import AuditAction, Role, VerificationStatus
from tests.conftest import CommittedDb, db_test_url, make_test_config, run_concurrently

pytestmark = [pytest.mark.db, pytest.mark.slow]

EMAIL = "boss.example@ahduni.edu.in"


@pytest.fixture(autouse=True)
def _cli_uses_the_test_database(monkeypatch: pytest.MonkeyPatch) -> None:
    config = make_test_config(DATABASE_URL=SecretStr(db_test_url()))
    monkeypatch.setattr(cli, "get_config", lambda: config)


async def test_the_command_commits_the_grant_and_its_audit_row(
    committed_db: CommittedDb, capsys: pytest.CaptureFixture[str]
) -> None:
    code = await cli._grant_super_admin_command("  Boss.Example@AhdUni.edu.in ")

    assert code == EXIT_OK
    assert f"Created {EMAIL} as super_admin" in capsys.readouterr().out
    async with committed_db.session() as check:
        [user] = (await check.execute(select(User))).scalars()
        [audit] = (await check.execute(select(AuditLog))).scalars()
    assert (user.email, user.role, user.verification_status) == (
        EMAIL,
        Role.SUPER_ADMIN,
        VerificationStatus.APPROVED,
    )
    assert audit.action_type == AuditAction.SUPER_ADMIN_GRANTED_CLI
    assert audit.actor_id is None
    assert audit.target_id == str(user.id)


async def test_running_it_twice_changes_nothing_the_second_time_but_audits_both(
    committed_db: CommittedDb, capsys: pytest.CaptureFixture[str]
) -> None:
    assert await cli._grant_super_admin_command(EMAIL) == EXIT_OK
    assert await cli._grant_super_admin_command(EMAIL) == EXIT_OK

    assert "already super_admin; nothing changed" in capsys.readouterr().out
    async with committed_db.session() as check:
        users = list((await check.execute(select(User))).scalars())
        audits = list((await check.execute(select(AuditLog))).scalars())
    assert len(users) == 1
    assert len(audits) == 2


async def test_two_simultaneous_grants_for_a_new_email_leave_one_user_and_one_audit_row(
    committed_db: CommittedDb,
) -> None:
    # Two operators run the break-glass command at once for the same, not yet existing, email.
    # The loser hits uq_users_email and its whole transaction (user and audit row) rolls back;
    # it exits with the IntegrityError (re-running it reports "already super_admin").
    outcomes = await run_concurrently(
        cli._grant_super_admin_command(EMAIL), cli._grant_super_admin_command(EMAIL)
    )

    async with committed_db.session() as check:
        users = list((await check.execute(select(User))).scalars())
        audits = list((await check.execute(select(AuditLog))).scalars())
    assert len(users) == 1
    assert users[0].role == Role.SUPER_ADMIN
    assert len(audits) == 1
    assert EXIT_OK in outcomes
    assert all(o == EXIT_OK or isinstance(o, IntegrityError) for o in outcomes)
