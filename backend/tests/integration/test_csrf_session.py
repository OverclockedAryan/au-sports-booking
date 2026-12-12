"""CSRF token and Origin checks with real users, sessions and ``get_current_user`` (#27).

The full rule matrix is in ``tests/unit/test_csrf.py``; these tests show the checks working
together with sessions loaded from PostgreSQL.
"""

import pytest
from fastapi import FastAPI
from sqlalchemy.ext.asyncio import AsyncSession

from app.auth.dependencies import CurrentUser
from app.auth.session import CSRF_COOKIE, SESSION_COOKIE
from tests.conftest import TEST_COOKIE_DOMAIN, ClientAs, MakeUser

pytestmark = pytest.mark.db

WHOAMI_PATH = "/api/v1/_test/csrf-whoami"
LOGOUT_PATH = "/api/v1/auth/logout"
CSRF_FAILED = {"error_code": "CSRF_FAILED", "message": "Please refresh the page and try again."}


@pytest.fixture(autouse=True)
def _protected_mutation(test_app: FastAPI) -> None:
    @test_app.post(WHOAMI_PATH)
    async def _whoami(user: CurrentUser) -> dict[str, str]:
        return {"id": str(user.id)}


async def test_signed_in_mutation_with_token_and_origin_reaches_the_user(
    make_user: MakeUser, client_as: ClientAs
) -> None:
    user = await make_user()

    resp = await client_as(user).post(WHOAMI_PATH)

    assert resp.status_code == 200
    assert resp.json() == {"id": str(user.id)}


async def test_another_users_token_is_refused_even_when_planted_as_the_cookie(
    make_user: MakeUser, client_as: ClientAs
) -> None:
    alice, bob = await make_user(), await make_user()
    alice_client, bob_client = client_as(alice), client_as(bob)
    bobs_token = bob_client.headers["X-CSRF-Token"]

    header_only = await alice_client.post(WHOAMI_PATH, headers={"X-CSRF-Token": bobs_token})
    alice_client.cookies.set(CSRF_COOKIE, bobs_token, domain=TEST_COOKIE_DOMAIN)
    header_and_cookie = await alice_client.post(WHOAMI_PATH, headers={"X-CSRF-Token": bobs_token})

    for resp in (header_only, header_and_cookie):
        assert resp.status_code == 403
        assert resp.json() == CSRF_FAILED


async def test_disallowed_origin_is_refused_for_a_signed_in_user(
    make_user: MakeUser, client_as: ClientAs
) -> None:
    user = await make_user()

    resp = await client_as(user).post(WHOAMI_PATH, headers={"Origin": "https://evil.example"})

    assert resp.status_code == 403
    assert resp.json() == CSRF_FAILED


async def test_forged_logout_keeps_the_session(make_user: MakeUser, client_as: ClientAs) -> None:
    user = await make_user()
    client = client_as(user)

    forged = await client.post(LOGOUT_PATH, headers={"X-CSRF-Token": "forged.token"})

    assert forged.status_code == 403
    assert forged.json() == CSRF_FAILED
    assert "set-cookie" not in forged.headers
    assert client.cookies.get(SESSION_COOKIE) is not None
    assert (await client.post(WHOAMI_PATH)).status_code == 200

    logout = await client.post(LOGOUT_PATH)

    assert logout.status_code == 204
    assert client.cookies.get(SESSION_COOKIE) is None


async def test_correct_token_for_a_deleted_user_gets_401_not_403(
    db_session: AsyncSession, make_user: MakeUser, client_as: ClientAs
) -> None:
    user = await make_user()
    client = client_as(user)

    await db_session.delete(user)
    await db_session.flush()
    resp = await client.post(WHOAMI_PATH)

    assert resp.status_code == 401
    assert resp.json()["error_code"] == "UNAUTHENTICATED"
