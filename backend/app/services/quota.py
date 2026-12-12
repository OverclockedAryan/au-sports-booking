"""Daily quota rules shared by ``GET /slots``, ``POST /bookings`` and ``GET /me/quota/today``.

One implementation of booking-engine.md section 2 step 7, so the numbers on the grid, in the
booking transaction and on the quota endpoint can never disagree. Each spot counts 1 and both
``CONFIRMED`` and ``NO_SHOW`` bookings use quota; cancelled ones do not.

``quota_blocker`` loads the caller's bookings for the day (one query). A caller that checks many
slots (the grid) loads them once with ``load_day_usage`` and calls ``blocker_for_usage`` per slot.
"""

import datetime as dt
from collections.abc import Sequence
from typing import Literal

from sqlalchemy.ext.asyncio import AsyncSession

from app.models.enums import QuotaScope, Role
from app.models.sport import Sport, Venue
from app.models.system_settings import SystemSettings
from app.models.user import User
from app.repositories import bookings as bookings_repo
from app.repositories.bookings import DayBooking

QuotaBlocker = Literal["daily", "per_court", "max_courts"]


def effective_daily_quota(settings: SystemSettings, sport: Sport) -> int:
    """The sport's ``daily_quota_override`` if set, else ``default_daily_quota``."""
    return sport.daily_quota_override or settings.default_daily_quota


async def load_day_usage(session: AsyncSession, user: User, day: dt.date) -> Sequence[DayBooking]:
    """The user's quota-using bookings (``CONFIRMED`` + ``NO_SHOW``) on one IST date."""
    return await bookings_repo.list_quota_bookings_for_user_on_day(session, user.id, day)


def blocker_for_usage(
    settings: SystemSettings,
    user: User,
    venue: Venue,
    sport: Sport,
    usage: Sequence[DayBooking],
) -> QuotaBlocker | None:
    """Why ``user`` cannot book another spot on ``venue`` that day, or ``None``.

    ``usage`` is ``load_day_usage`` for that day. ``'daily'`` = the per-sport quota is used up
    (``quota_scope = 'per_sport'``), ``'per_court'`` = the quota on this court is used up
    (``'per_court'``), ``'max_courts'`` = the student already plays on ``max_courts_per_day``
    other courts. Staff never have a quota.
    """
    if user.role != Role.STUDENT:
        return None
    quota = effective_daily_quota(settings, sport)
    if settings.quota_scope == QuotaScope.PER_SPORT:
        if sum(1 for b in usage if b.sport_id == sport.id) >= quota:
            return "daily"
    elif sum(1 for b in usage if b.venue_id == venue.id) >= quota:
        return "per_court"
    cap = settings.max_courts_per_day
    if cap is not None and len({b.venue_id for b in usage if b.venue_id != venue.id}) >= cap:
        return "max_courts"
    return None


async def quota_blocker(
    session: AsyncSession,
    settings: SystemSettings,
    user: User,
    venue: Venue,
    sport: Sport,
    day: dt.date,
) -> QuotaBlocker | None:
    """``blocker_for_usage`` after loading the user's bookings for ``day`` (one query).

    ``POST /bookings`` calls this under its locks (users -> sports -> venues), so the count it
    sees cannot change before its insert.
    """
    usage = await load_day_usage(session, user, day)
    return blocker_for_usage(settings, user, venue, sport, usage)


__all__ = [
    "QuotaBlocker",
    "blocker_for_usage",
    "effective_daily_quota",
    "load_day_usage",
    "quota_blocker",
]
