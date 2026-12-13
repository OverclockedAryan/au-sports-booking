"""``validate_onboarding_details`` (#34): shared by onboarding (#35) and ID-check corrections."""

from datetime import UTC, datetime

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.errors import ApiError, ErrorCode
from app.services.onboarding import (
    ADMISSION_YEAR_MAX_AGE_YEARS,
    CONSENT_REQUIRED_MESSAGE,
    INVALID_ADMISSION_YEAR_MESSAGE,
    INVALID_PROGRAM_MESSAGE,
    InvalidOnboardingError,
    admission_year_range,
    validate_onboarding_details,
)
from tests.conftest import FreezeTime
from tests.factories import make_program

pytestmark = pytest.mark.db

YEAR = 2026


@pytest.fixture(autouse=True)
def _frozen_year(frozen_time: FreezeTime) -> None:
    frozen_time(datetime(YEAR, 6, 15, 12, 0, tzinfo=UTC))


async def _validate(
    session: AsyncSession,
    *,
    program_id: int | None,
    admission_year: int | None = YEAR,
    consent: bool | None = True,
    require_consent: bool = True,
) -> object:
    return await validate_onboarding_details(
        session,
        program_id=program_id,
        admission_year=admission_year,
        consent=consent,
        require_consent=require_consent,
    )


def test_year_range_is_this_year_down_ten() -> None:
    assert ADMISSION_YEAR_MAX_AGE_YEARS == 10
    assert admission_year_range() == (YEAR - 10, YEAR)


async def test_the_year_range_does_not_depend_on_any_programme(db_session: AsyncSession) -> None:
    """ADR-012 / #148: programmes have no length any more, so adding one moves nothing."""
    before = admission_year_range()
    await make_program(db_session, name="A very long programme")

    assert admission_year_range() == before == (YEAR - 10, YEAR)


@pytest.mark.xfail(
    strict=True,
    reason=(
        "Product question (#148, ADR-012): the 10-year admission-year lookback was the largest "
        "programme duration, which no longer exists, and faculty and staff now use the same flow "
        "and may have joined AU earlier. The docs give no new rule, so the bound stays "
        "ADMISSION_YEAR_MAX_AGE_YEARS = 10 until the team decides."
    ),
)
async def test_someone_who_joined_au_more_than_ten_years_ago_can_onboard(
    db_session: AsyncSession,
) -> None:
    program = await make_program(db_session)

    result = await _validate(db_session, program_id=program.id, admission_year=YEAR - 15)

    assert result is program


@pytest.mark.parametrize("year", [YEAR, YEAR - 10])
async def test_accepts_boundary_years(db_session: AsyncSession, year: int) -> None:
    program = await make_program(db_session)

    result = await _validate(db_session, program_id=program.id, admission_year=year)

    assert result is program


@pytest.mark.parametrize("year", [YEAR + 1, YEAR - 11, None])
async def test_rejects_years_outside_the_range(db_session: AsyncSession, year: int | None) -> None:
    program = await make_program(db_session)

    with pytest.raises(InvalidOnboardingError) as excinfo:
        await _validate(db_session, program_id=program.id, admission_year=year)

    assert excinfo.value.message == INVALID_ADMISSION_YEAR_MESSAGE


async def test_rejects_unknown_and_missing_programme(db_session: AsyncSession) -> None:
    # Out-of-range ids (int4 is at most 2,147,483,647) are refused before reaching PostgreSQL.
    for program_id in (999_999, None, 0, -1, 2_147_483_648, 10**30):
        with pytest.raises(InvalidOnboardingError) as excinfo:
            await _validate(db_session, program_id=program_id)
        assert excinfo.value.message == INVALID_PROGRAM_MESSAGE


async def test_rejects_inactive_programme(db_session: AsyncSession) -> None:
    program = await make_program(db_session, is_active=False)

    with pytest.raises(InvalidOnboardingError) as excinfo:
        await _validate(db_session, program_id=program.id)

    assert excinfo.value.message == INVALID_PROGRAM_MESSAGE


@pytest.mark.parametrize("consent", [False, None])
async def test_rejects_missing_consent_when_required(
    db_session: AsyncSession, consent: bool | None
) -> None:
    program = await make_program(db_session)

    with pytest.raises(InvalidOnboardingError) as excinfo:
        await _validate(db_session, program_id=program.id, consent=consent)

    assert excinfo.value.message == CONSENT_REQUIRED_MESSAGE


async def test_consent_is_ignored_when_not_required(db_session: AsyncSession) -> None:
    program = await make_program(db_session)

    result = await _validate(db_session, program_id=program.id, consent=None, require_consent=False)

    assert result is program


async def test_error_is_the_400_invalid_onboarding_envelope(db_session: AsyncSession) -> None:
    with pytest.raises(ApiError) as excinfo:
        await _validate(db_session, program_id=None)

    assert excinfo.value.status_code == 400
    assert excinfo.value.error_code is ErrorCode.INVALID_ONBOARDING


@pytest.mark.parametrize("program_id", [2**31, 2**63, -(2**31) - 1, 0, -1])
async def test_an_id_outside_integer_range_is_unknown_not_a_database_error(
    db_session: AsyncSession, program_id: int
) -> None:
    # Also the path of the staff correction (#42): the id never reaches PostgreSQL.
    with pytest.raises(InvalidOnboardingError) as excinfo:
        await _validate(db_session, program_id=program_id)

    assert excinfo.value.message == INVALID_PROGRAM_MESSAGE
