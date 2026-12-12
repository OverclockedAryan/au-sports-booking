"""Fixtures for the role-matrix tests: the default settings row and one signed-in user per role."""

import httpx
import pytest
from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import Role, VerificationStatus
from app.models.user import User
from tests.authz.harness import PENDING_ROWS
from tests.authz.role_matrix import ROLES
from tests.conftest import ClientAs, MakeUser


@pytest.fixture
async def default_settings(db_session: AsyncSession) -> None:
    """The ``system_settings`` row with its documented defaults (``id_approver_roles`` SA + RA)."""
    await db_session.execute(text("INSERT INTO system_settings (id) VALUES (1)"))


@pytest.fixture
async def users_by_role(default_settings: None, make_user: MakeUser) -> dict[str, User]:
    """One user per role name in the table; the student is approved, so only the role matters."""
    users: dict[str, User] = {}
    for role in ROLES:
        status = VerificationStatus.APPROVED if role == Role.STUDENT else None
        users[role] = await make_user(role=Role(role), verification_status=status)
    return users


@pytest.fixture
def clients_by_role(
    users_by_role: dict[str, User], client_as: ClientAs
) -> dict[str, httpx.AsyncClient]:
    """``role name -> client`` signed in as that role (session, CSRF cookie and header, Origin)."""
    return {role: client_as(user) for role, user in users_by_role.items()}


def pytest_terminal_summary(
    terminalreporter: pytest.TerminalReporter, config: pytest.Config
) -> None:
    """List the role-matrix rows that were skipped because their route does not exist yet."""
    pending = config.stash.get(PENDING_ROWS, [])
    if not pending:
        return
    terminalreporter.section("role matrix: rows skipped until their route is registered")
    for row in sorted(pending):
        terminalreporter.write_line(row)
    terminalreporter.write_line(f"{len(pending)} row(s) skipped")
