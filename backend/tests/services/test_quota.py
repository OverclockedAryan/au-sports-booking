"""Unit tests for the shared quota rules (no database); booking-engine.md section 2 step 7."""

import uuid
from datetime import datetime, timedelta

import pytest

from app.core.time import IST
from app.models.enums import BookingStatus, QuotaScope, Role
from app.models.sport import Sport, Venue
from app.models.system_settings import SystemSettings
from app.models.user import User
from app.repositories.bookings import DayBooking
from app.services.quota import blocker_for_usage, effective_daily_quota

START = datetime(2026, 12, 14, 9, tzinfo=IST)


def make_settings(
    *, scope: QuotaScope = QuotaScope.PER_SPORT, default: int = 1, max_courts: int | None = None
) -> SystemSettings:
    return SystemSettings(
        id=1, quota_scope=scope, default_daily_quota=default, max_courts_per_day=max_courts
    )


def sport(sport_id: int = 1, override: int | None = None) -> Sport:
    return Sport(id=sport_id, name=f"S{sport_id}", daily_quota_override=override)


def court(venue_id: int, sport_id: int = 1) -> Venue:
    return Venue(id=venue_id, sport_id=sport_id, name=f"C{venue_id}", capacity=1)


def user(role: Role = Role.STUDENT) -> User:
    return User(id=uuid.uuid4(), role=role)


def used(
    venue_id: int,
    sport_id: int = 1,
    status: BookingStatus = BookingStatus.CONFIRMED,
    hour: int = 0,
) -> DayBooking:
    start = START + timedelta(hours=hour)
    return DayBooking(
        uuid.uuid4(), uuid.uuid4(), venue_id, sport_id, start, start + timedelta(hours=1), status
    )


def test_effective_quota_prefers_the_sport_override() -> None:
    settings = make_settings(default=1)

    assert effective_daily_quota(settings, sport(override=3)) == 3
    assert effective_daily_quota(settings, sport(override=None)) == 1


def test_no_bookings_means_no_blocker() -> None:
    assert blocker_for_usage(make_settings(), user(), court(1), sport(), []) is None


def test_per_sport_quota_used_blocks_every_court_of_the_sport() -> None:
    usage = [used(1)]

    assert blocker_for_usage(make_settings(), user(), court(1), sport(), usage) == "daily"
    assert blocker_for_usage(make_settings(), user(), court(2), sport(), usage) == "daily"


def test_per_sport_quota_of_another_sport_does_not_count() -> None:
    usage = [used(9, sport_id=2)]

    assert blocker_for_usage(make_settings(), user(), court(1), sport(1), usage) is None


def test_per_sport_quota_override_raises_the_limit() -> None:
    usage = [used(1), used(1, hour=1)]
    settings = make_settings()

    assert blocker_for_usage(settings, user(), court(2), sport(override=3), usage) is None
    assert blocker_for_usage(settings, user(), court(2), sport(override=2), usage) == "daily"


def test_per_court_scope_only_blocks_the_used_court() -> None:
    settings = make_settings(scope=QuotaScope.PER_COURT)
    usage = [used(1)]

    assert blocker_for_usage(settings, user(), court(1), sport(), usage) == "per_court"
    assert blocker_for_usage(settings, user(), court(2), sport(), usage) is None


def test_no_show_uses_quota() -> None:
    usage = [used(1, status=BookingStatus.NO_SHOW)]

    assert blocker_for_usage(make_settings(), user(), court(1), sport(), usage) == "daily"


def test_max_courts_blocks_a_new_court_but_not_one_already_used() -> None:
    settings = make_settings(default=5, max_courts=1)
    usage = [used(1)]

    assert blocker_for_usage(settings, user(), court(2), sport(), usage) == "max_courts"
    assert blocker_for_usage(settings, user(), court(1), sport(), usage) is None


def test_max_courts_counts_distinct_courts_across_sports() -> None:
    settings = make_settings(default=5, max_courts=2)
    usage = [used(1), used(1, hour=1), used(7, sport_id=2)]

    assert blocker_for_usage(settings, user(), court(3), sport(), usage) == "max_courts"


def test_max_courts_null_is_unlimited() -> None:
    usage = [used(1), used(2), used(3)]

    assert blocker_for_usage(make_settings(default=9), user(), court(4), sport(), usage) is None


def test_scope_blocker_wins_over_max_courts() -> None:
    settings = make_settings(max_courts=1)

    assert blocker_for_usage(settings, user(), court(2), sport(), [used(1)]) == "daily"


@pytest.mark.parametrize("role", [Role.SUPER_ADMIN, Role.RECEPTION_ADMIN, Role.VIEW_ONLY])
def test_staff_never_have_a_blocker(role: Role) -> None:
    settings = make_settings(max_courts=1)

    assert blocker_for_usage(settings, user(role), court(2), sport(), [used(1)]) is None


def test_per_court_scope_uses_the_sport_override_and_counts_no_shows() -> None:
    settings = make_settings(scope=QuotaScope.PER_COURT, default=1)
    usage = [used(1), used(1, status=BookingStatus.NO_SHOW, hour=2)]

    assert blocker_for_usage(settings, user(), court(1), sport(override=3), usage) is None
    assert blocker_for_usage(settings, user(), court(1), sport(override=2), usage) == "per_court"
    assert blocker_for_usage(settings, user(), court(2), sport(override=2), usage) is None


def test_usage_above_a_lowered_quota_still_blocks() -> None:
    usage = [used(1, hour=h) for h in range(3)]

    assert blocker_for_usage(make_settings(default=2), user(), court(1), sport(), usage) == "daily"


def test_max_courts_counts_no_show_courts() -> None:
    settings = make_settings(default=5, max_courts=1)
    usage = [used(1, status=BookingStatus.NO_SHOW)]

    assert blocker_for_usage(settings, user(), court(2), sport(), usage) == "max_courts"


def test_max_courts_lowered_below_courts_already_used_blocks_even_a_used_court() -> None:
    # Two courts used, then the cap dropped to 1: the other used court alone reaches the cap.
    settings = make_settings(default=5, max_courts=1)
    usage = [used(1), used(2, hour=1)]

    assert blocker_for_usage(settings, user(), court(1), sport(), usage) == "max_courts"
    assert blocker_for_usage(settings, user(), court(3), sport(), usage) == "max_courts"
