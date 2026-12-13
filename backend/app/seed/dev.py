"""Development seed (``python -m app.seed --dev``): sample data so every screen has something.

Sample sports and courts, programmes, staff in each role, students in every verification state with
placeholder ID photos, bookings around "now", blocks and a few Activity log rows. Never in
production: the CLI refuses ``--dev`` unless ``APP_ENV`` is explicitly ``development`` or
``test``, before it connects. Every account has a ``devseed.`` email; nobody can sign in as these
people with Google, they are data only.

A re-run creates no duplicates and changes no existing row:

- the sample sports and courts are created only while there are no sports at all, so a court
  renamed, closed or re-sized is never re-created;
- programmes are created if missing by name, users by email;
- bookings are skipped for any date that already has dev-student bookings;
- a block is skipped where a block or a confirmed booking already overlaps (the series when it is
  already running);
- audit rows are written only together with the row they describe (``audit_logs`` is
  append-only, so existing ones are never rewritten).

No ``email_outbox`` rows. Logs counts, dates and court names only, never emails or names.
"""

import enum
import logging
import uuid
from collections import defaultdict
from collections.abc import Callable, Iterable, Sequence
from dataclasses import dataclass, field
from datetime import date, datetime, time, timedelta
from pathlib import Path
from typing import Final

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.time import IST, to_ist
from app.models.admin_block import AdminBlock
from app.models.booking import Booking
from app.models.enums import (
    AuditAction,
    AuditTarget,
    BookingStatus,
    RejectionCode,
    Role,
    VerificationStatus,
)
from app.models.program import Program
from app.models.sport import Sport, Venue
from app.models.system_settings import SystemSettings
from app.models.user import User
from app.repositories.admin_blocks import find_overlapping
from app.repositories.audit_logs import add_audit_log
from app.repositories.bookings import (
    count_confirmed_overlapping,
    lowest_free_spot,
    taken_spot_numbers,
)
from app.repositories.system_settings import get_system_settings
from app.seed.photos import CardSide, placeholder_id_card
from app.seed.slots import SeedTimes, Slot, day_slots, plan_seed_times
from app.storage.id_cards import new_relative_path, resolve, write_new_file

logger = logging.getLogger(__name__)

DEV_EMAIL_PREFIX: Final = "devseed."
AU_EMAIL_DOMAIN: Final = "@ahduni.edu.in"


def dev_email(local_part: str) -> str:
    """``devseed.<local_part>@ahduni.edu.in``."""
    return f"{DEV_EMAIL_PREFIX}{local_part}{AU_EMAIL_DOMAIN}"


# Sample only: the real list is pending. Programmes are names only and never affect expiry
# (ADR-012, #148). (name, is_active)
SAMPLE_PROGRAMS: Final[tuple[tuple[str, bool], ...]] = (
    ("BTech", True),
    ("BSc", True),
    ("BA", True),
    ("BBA", True),
    ("IMBA", True),
    ("IMBTech", True),
    ("Integrated MSc Life Sciences", True),
    ("Old Programme (inactive)", False),
)


@dataclass(frozen=True)
class StaffSpec:
    """One dev staff account; ``full_name=None`` = pre-created on Staff & roles, never signed in."""

    local_part: str
    role: Role
    full_name: str | None


SUPER_ADMIN: Final = "superadmin"
RECEPTION_ADMIN: Final = "reception"

DEV_STAFF: Final[tuple[StaffSpec, ...]] = (
    StaffSpec(SUPER_ADMIN, Role.SUPER_ADMIN, "Meera Sample"),
    StaffSpec("superadmin2", Role.SUPER_ADMIN, None),
    StaffSpec(RECEPTION_ADMIN, Role.RECEPTION_ADMIN, "Rohan Sample"),
    StaffSpec("viewonly", Role.VIEW_ONLY, "Kavya Sample"),
)


class StudentKind(enum.Enum):
    """Where a dev student is in onboarding and ID verification."""

    WAITING = enum.auto()  # PENDING with photos: in the ID checks queue
    REUPLOAD = enum.auto()  # PENDING again with new photos after a rejection
    APPROVED = enum.auto()
    EXPIRING_SOON = enum.auto()  # APPROVED, verified_until in EXPIRING_SOON_DAYS
    REVOKED = enum.auto()  # ID rejected (PHOTO_UNCLEAR)
    EXPIRED = enum.auto()  # verified_until was yesterday
    NOT_STARTED = enum.auto()  # PENDING, no programme, photos or consent yet


@dataclass(frozen=True)
class StudentSpec:
    """One dev student, ``devseed.studentNN@ahduni.edu.in``."""

    number: int
    full_name: str
    kind: StudentKind

    @property
    def local_part(self) -> str:
        return f"student{self.number:02d}"


DEV_STUDENTS: Final[tuple[StudentSpec, ...]] = (
    StudentSpec(1, "Aarav Sample", StudentKind.WAITING),
    StudentSpec(2, "Diya Sample", StudentKind.WAITING),
    StudentSpec(3, "Kabir Sample", StudentKind.WAITING),
    StudentSpec(4, "Ananya Sample", StudentKind.WAITING),
    StudentSpec(5, "Vihaan Sample", StudentKind.REUPLOAD),
    StudentSpec(6, "Ishaan Sample", StudentKind.APPROVED),
    StudentSpec(7, "Saanvi Sample", StudentKind.APPROVED),
    StudentSpec(8, "Arjun Sample", StudentKind.APPROVED),
    StudentSpec(9, "Myra Sample", StudentKind.APPROVED),
    StudentSpec(10, "Reyansh Sample", StudentKind.APPROVED),
    StudentSpec(11, "Ira Sample", StudentKind.APPROVED),
    StudentSpec(12, "Anika Sample", StudentKind.EXPIRING_SOON),
    StudentSpec(13, "Advait Sample", StudentKind.REVOKED),
    StudentSpec(14, "Kiara Sample", StudentKind.EXPIRED),
    StudentSpec(15, "Dhruv Sample", StudentKind.NOT_STARTED),
)

APPROVED_KINDS: Final = frozenset({StudentKind.APPROVED, StudentKind.EXPIRING_SOON})
APPROVED_VALID_DAYS: Final = 120
EXPIRING_SOON_DAYS: Final = 20
REVOKED_MESSAGE: Final = "The front photo is too blurry to read. Please retake it in good light."
EARLIER_REJECTION_MESSAGE: Final = "The back photo is too dark to read. Please retake it."

# Sample sports and courts, (court name, capacity), for development only. Production has none: a
# Super admin enters the real ones, each a whole court (decision #61, #152). The shared courts
# here (capacity > 1) keep the shared-spots code paths that ADR-008 leaves in the schema (#153)
# visible in development; they are not AU's courts.
SAMPLE_SPORTS: Final[tuple[tuple[str, tuple[tuple[str, int], ...]], ...]] = (
    ("Badminton", (("Badminton Court 1", 4), ("Badminton Court 2", 4), ("Badminton Court 3", 4))),
    ("Table Tennis", (("Table 1", 2), ("Table 2", 2))),
    ("Tennis", (("Tennis Court", 1),)),
    ("Basketball", (("Basketball Court", 1),)),
    ("Football", (("Football Ground", 1),)),
    ("Hockey", (("Hockey Ground", 1),)),
)

# Courts by (sport name, court name), as SAMPLE_SPORTS names them.
COURT_1: Final = ("Badminton", "Badminton Court 1")
COURT_2: Final = ("Badminton", "Badminton Court 2")
COURT_3: Final = ("Badminton", "Badminton Court 3")
TABLE_1: Final = ("Table Tennis", "Table 1")
TABLE_2: Final = ("Table Tennis", "Table 2")
TENNIS_COURT: Final = ("Tennis", "Tennis Court")

ADMIN_CANCEL_REASON: Final = "Court closed for cleaning"
HISTORY_DAYS: Final = 7

# A one-off block today, and a recurring series (weekdays: Mon = 0).
WSP_REASON: Final = "WSP"
WSP_TIMES: Final = (time(16, 0), time(17, 30))
SERIES_REASON: Final = "Team practice"
SERIES_TIMES: Final = (time(8, 0), time(9, 30))
SERIES_WEEKDAYS: Final = (0, 2, 4)
SERIES_SPAN_DAYS: Final = 28


@dataclass
class DevSeedResult:
    """What one dev seed run created, and the photo files it wrote."""

    sports_created: int = 0
    courts_created: int = 0
    programs_created: int = 0
    staff_created: int = 0
    students_created: int = 0
    photos_written: int = 0
    blocks_created: int = 0
    bookings_created: int = 0
    audit_logs_created: int = 0
    # The date of the upcoming bookings (today, or tomorrow late in the day).
    booking_day: date | None = None
    written_files: list[Path] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        """True when the run inserted a row or wrote a file."""
        return any(
            (
                self.sports_created,
                self.courts_created,
                self.programs_created,
                self.staff_created,
                self.students_created,
                self.photos_written,
                self.blocks_created,
                self.bookings_created,
                self.audit_logs_created,
            )
        )


def remove_files(paths: Iterable[Path]) -> None:
    """Delete the photo files of a run that did not commit (backstop: the orphan sweep)."""
    failed = 0
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            failed += 1
    if failed:
        logger.warning("dev seed: could not remove %d uncommitted placeholder photo(s)", failed)


async def seed_dev(session: AsyncSession, storage_dir: Path, now: datetime) -> DevSeedResult:
    """Add the dev sample data around ``now`` (timezone-aware; converted to IST).

    Run after ``seed_base()``: it needs the settings row. It adds the sample courts itself, only
    while there are no sports. Flushes but never commits. Placeholder photos are written under
    ``storage_dir`` before the caller commits: if this function fails it removes them itself; if
    the commit fails, the caller removes ``result.written_files`` (``remove_files()``).
    """
    now = to_ist(now)
    result = DevSeedResult()
    try:
        sample = await seed_sample_courts(session)
        result.sports_created = sample.sports_created
        result.courts_created = sample.courts_created
        programs = await _ensure_programs(session, result)
        staff = await _ensure_staff(session, now, result)
        students = await _ensure_students(session, storage_dir, now, programs, staff, result)
        courts = await _open_courts(session)
        await _ensure_blocks(session, now, courts, staff[SUPER_ADMIN], result)
        await _ensure_bookings(session, now, courts, students, staff[RECEPTION_ADMIN], result)
    except BaseException:
        remove_files(result.written_files)
        result.written_files.clear()
        raise
    return result


# --- Programmes and users ------------------------------------------------------------------


async def _ensure_programs(session: AsyncSession, result: DevSeedResult) -> dict[str, Program]:
    names = [name for name, _ in SAMPLE_PROGRAMS]
    programs = {
        program.name: program
        for program in await session.scalars(select(Program).where(Program.name.in_(names)))
    }
    for name, is_active in SAMPLE_PROGRAMS:
        if name not in programs:
            program = Program(name=name, is_active=is_active)
            session.add(program)
            programs[name] = program
            result.programs_created += 1
    await session.flush()
    return programs


async def _users_by_email(session: AsyncSession, emails: Sequence[str]) -> dict[str, User]:
    users = await session.scalars(select(User).where(User.email.in_(emails)))
    return {user.email: user for user in users}


async def _ensure_staff(
    session: AsyncSession, now: datetime, result: DevSeedResult
) -> dict[str, User]:
    users = await _users_by_email(session, [dev_email(spec.local_part) for spec in DEV_STAFF])
    for spec in DEV_STAFF:
        email = dev_email(spec.local_part)
        if email in users:
            continue
        signed_in = spec.full_name is not None
        user = User(
            email=email,
            full_name=spec.full_name,
            role=spec.role,
            # Staff are always APPROVED and never expire (ck_users_staff_always_approved).
            verification_status=VerificationStatus.APPROVED,
            verified_until=None,
            last_sign_in_at=now - timedelta(hours=1) if signed_in else None,
            created_at=now - timedelta(days=180 if signed_in else 2),
        )
        session.add(user)
        users[email] = user
        result.staff_created += 1
    await session.flush()
    return {spec.local_part: users[dev_email(spec.local_part)] for spec in DEV_STAFF}


class _Photos:
    """Writes placeholder photos under the storage directory, generating each side once."""

    def __init__(self, storage_dir: Path, result: DevSeedResult) -> None:
        self._storage_dir = storage_dir
        self._result = result
        self._images: dict[CardSide, bytes] = {}

    def _write(self, rel_path: str, side: CardSide) -> None:
        if side not in self._images:
            self._images[side] = placeholder_id_card(side)
        path = write_new_file(rel_path, self._storage_dir, self._images[side])
        self._result.written_files.append(path)
        self._result.photos_written += 1

    def new_pair(self) -> tuple[str, str]:
        """Write a front and a back photo at new random paths; return the two paths."""
        front, back = new_relative_path(), new_relative_path()
        self._write(front, "front")
        self._write(back, "back")
        return front, back

    def restore_missing(self, user: User) -> None:
        """Rewrite a placeholder at a stored path whose file is gone (e.g. a new volume)."""
        stored: tuple[tuple[CardSide, str | None], ...] = (
            ("front", user.id_card_front_path),
            ("back", user.id_card_back_path),
        )
        for side, rel_path in stored:
            if rel_path is not None and not resolve(rel_path, self._storage_dir).exists():
                self._write(rel_path, side)


def _new_student(
    spec: StudentSpec,
    index: int,
    now: datetime,
    programs: Sequence[Program],
    approver: User,
    rejecter: User,
) -> User:
    """A student row for ``spec`` (photo paths are added by the caller)."""
    today = now.date()
    user = User(
        email=dev_email(spec.local_part),
        full_name=spec.full_name,
        role=Role.STUDENT,
        verification_status=VerificationStatus.PENDING,
        last_sign_in_at=now - timedelta(hours=1),
    )
    if spec.kind is StudentKind.NOT_STARTED:
        user.created_at = user.last_sign_in_at = now - timedelta(hours=1)
        return user

    user.program_id = programs[index % len(programs)].id
    joined = now - timedelta(days=30)
    uploaded = joined + timedelta(minutes=10)
    match spec.kind:
        case StudentKind.WAITING:
            # Uploaded a few hours apart, so the ID checks queue has an order.
            uploaded = now - timedelta(hours=2 * (index + 1))
            joined = uploaded - timedelta(minutes=10)
        case StudentKind.REUPLOAD:
            # Rejected earlier, then uploaded new photos: PENDING again, the last rejection kept.
            joined = now - timedelta(days=5)
            uploaded = now - timedelta(hours=1)
            user.rejection_code = RejectionCode.PHOTO_UNCLEAR
            user.rejection_message = EARLIER_REJECTION_MESSAGE
            user.rejected_at = now - timedelta(days=3)
            user.rejected_by = rejecter.id
        case StudentKind.APPROVED | StudentKind.EXPIRING_SOON:
            user.verification_status = VerificationStatus.APPROVED
            valid_days = (
                EXPIRING_SOON_DAYS
                if spec.kind is StudentKind.EXPIRING_SOON
                else APPROVED_VALID_DAYS
            )
            user.verified_until = today + timedelta(days=valid_days)
            user.approved_by = approver.id
            user.approved_at = uploaded + timedelta(days=1)
        case StudentKind.REVOKED:
            joined = now - timedelta(days=3)
            uploaded = joined + timedelta(minutes=10)
            user.verification_status = VerificationStatus.REVOKED
            user.rejection_code = RejectionCode.PHOTO_UNCLEAR
            user.rejection_message = REVOKED_MESSAGE
            user.rejected_at = now - timedelta(days=1)
            user.rejected_by = rejecter.id
        case StudentKind.EXPIRED:
            joined = now - timedelta(days=400)
            uploaded = joined + timedelta(minutes=10)
            user.verification_status = VerificationStatus.EXPIRED
            user.verified_until = today - timedelta(days=1)
            user.approved_by = approver.id
            user.approved_at = uploaded + timedelta(days=1)
    # Never later than the year they joined (and so than any approval).
    user.admission_year = joined.year - index % 4
    user.created_at = joined
    user.id_card_uploaded_at = uploaded
    # Photos are only stored with consent (ck_users_id_card_requires_consent).
    user.id_card_consent_at = uploaded
    return user


async def _ensure_students(
    session: AsyncSession,
    storage_dir: Path,
    now: datetime,
    programs: dict[str, Program],
    staff: dict[str, User],
    result: DevSeedResult,
) -> list[tuple[StudentSpec, User]]:
    users = await _users_by_email(session, [dev_email(spec.local_part) for spec in DEV_STUDENTS])
    open_programs = [programs[name] for name, is_active in SAMPLE_PROGRAMS if is_active]
    approver, rejecter = staff[SUPER_ADMIN], staff[RECEPTION_ADMIN]
    photos = _Photos(storage_dir, result)
    created: list[tuple[StudentSpec, User]] = []
    for index, spec in enumerate(DEV_STUDENTS):
        email = dev_email(spec.local_part)
        existing = users.get(email)
        if existing is not None:
            photos.restore_missing(existing)
            continue
        user = _new_student(spec, index, now, open_programs, approver, rejecter)
        if spec.kind is not StudentKind.NOT_STARTED:
            user.id_card_front_path, user.id_card_back_path = photos.new_pair()
        session.add(user)
        users[email] = user
        created.append((spec, user))
        result.students_created += 1
    await session.flush()

    for spec, user in created:
        if spec.kind in APPROVED_KINDS:
            await add_audit_log(
                session,
                actor_id=approver.id,
                action=AuditAction.ID_APPROVED,
                target_type=AuditTarget.USER,
                target_id=user.id,
                before={"verification_status": VerificationStatus.PENDING, "verified_until": None},
                after={
                    "verification_status": VerificationStatus.APPROVED,
                    "verified_until": user.verified_until,
                },
            )
            result.audit_logs_created += 1
    return [(spec, users[dev_email(spec.local_part)]) for spec in DEV_STUDENTS]


# --- Courts and blocks ---------------------------------------------------------------------


@dataclass(frozen=True)
class SampleCourtsResult:
    """What ``seed_sample_courts()`` created."""

    sports_created: int
    courts_created: int


async def seed_sample_courts(session: AsyncSession) -> SampleCourtsResult:
    """Add ``SAMPLE_SPORTS`` while there are no sports; any sport at all means hands off.

    The first step of ``seed_dev()``; flushes but never commits.
    """
    if await session.scalar(select(Sport.id).limit(1)) is not None:
        return SampleCourtsResult(sports_created=0, courts_created=0)
    sports = [
        Sport(
            name=sport_name,
            is_active=True,
            venues=[
                Venue(name=court_name, capacity=capacity, is_active=True)
                for court_name, capacity in courts
            ],
        )
        for sport_name, courts in SAMPLE_SPORTS
    ]
    session.add_all(sports)
    await session.flush()
    return SampleCourtsResult(
        sports_created=len(sports),
        courts_created=sum(len(courts) for _, courts in SAMPLE_SPORTS),
    )


async def _open_courts(session: AsyncSession) -> dict[tuple[str, str], Venue]:
    """Open courts of open sports by (sport name, court name)."""
    rows = await session.execute(
        select(Sport.name, Venue)
        .join_from(Sport, Venue, Venue.sport_id == Sport.id)
        .where(Sport.is_active.is_(True), Venue.is_active.is_(True))
    )
    return {(sport_name, venue.name): venue for sport_name, venue in rows}


def _at(day: date, at: time) -> datetime:
    return datetime.combine(day, at, tzinfo=IST)


def _court(courts: dict[tuple[str, str], Venue], key: tuple[str, str], what: str) -> Venue | None:
    venue = courts.get(key)
    if venue is None:
        logger.warning("dev seed: no open court %r in %r; skipped %s", key[1], key[0], what)
    return venue


def _block_details(
    venue: Venue, reason: str, times: tuple[time, time], days: int, **extra: object
) -> dict[str, object]:
    # The shape the Activity log mock uses for BLOCK_CREATED.
    return {
        "reason": reason,
        "start_time": times[0].strftime("%H:%M"),
        "end_time": times[1].strftime("%H:%M"),
        "days": days,
        "courts": 1,
        "venue_ids": [venue.id],
        **extra,
    }


async def _court_is_free(
    session: AsyncSession, venue: Venue, start: datetime, end: datetime
) -> bool:
    """No block and no confirmed booking on the court overlaps ``[start, end)``.

    A real block save cancels the bookings it covers (preemption, with emails); the seed only
    places a block where there is nothing to cancel.
    """
    if await find_overlapping(session, [venue.id], start, end):
        return False
    return await count_confirmed_overlapping(session, venue.id, start, end) == 0


async def _ensure_blocks(
    session: AsyncSession,
    now: datetime,
    courts: dict[tuple[str, str], Venue],
    creator: User,
    result: DevSeedResult,
) -> None:
    today = now.date()

    venue = _court(courts, COURT_3, "the WSP block")
    start, end = _at(today, WSP_TIMES[0]), _at(today, WSP_TIMES[1])
    if venue is not None and await _court_is_free(session, venue, start, end):
        block = AdminBlock(
            venue_id=venue.id,
            recurrence_group_id=None,
            block_date=today,
            start_time=start,
            end_time=end,
            reason=WSP_REASON,
            created_by=creator.id,
        )
        session.add(block)
        await session.flush()
        await add_audit_log(
            session,
            actor_id=creator.id,
            action=AuditAction.BLOCK_CREATED,
            target_type=AuditTarget.ADMIN_BLOCK,
            target_id=block.id,
            after=_block_details(venue, WSP_REASON, WSP_TIMES, 1),
        )
        result.blocks_created += 1
        result.audit_logs_created += 1

    venue = _court(courts, TABLE_2, "the Team practice series")
    if venue is None:
        return
    running = await session.scalar(
        select(AdminBlock.id)
        .where(
            AdminBlock.venue_id == venue.id,
            AdminBlock.recurrence_group_id.is_not(None),
            AdminBlock.reason == SERIES_REASON,
            AdminBlock.block_date >= today,
        )
        .limit(1)
    )
    if running is not None:
        return
    group_id = uuid.uuid4()
    days = [today + timedelta(days=offset) for offset in range(SERIES_SPAN_DAYS)]
    rows: list[AdminBlock] = []
    for day in (day for day in days if day.weekday() in SERIES_WEEKDAYS):
        start, end = _at(day, SERIES_TIMES[0]), _at(day, SERIES_TIMES[1])
        # Skip a date with another block (ex_admin_blocks_no_overlap) or a booking.
        if not await _court_is_free(session, venue, start, end):
            continue
        rows.append(
            AdminBlock(
                venue_id=venue.id,
                recurrence_group_id=group_id,
                block_date=day,
                start_time=start,
                end_time=end,
                reason=SERIES_REASON,
                created_by=creator.id,
            )
        )
    if not rows:
        return
    session.add_all(rows)
    await session.flush()
    await add_audit_log(
        session,
        actor_id=creator.id,
        action=AuditAction.BLOCK_CREATED,
        target_type=AuditTarget.BLOCK_SERIES,
        target_id=group_id,
        after=_block_details(
            venue,
            SERIES_REASON,
            SERIES_TIMES,
            len(rows),
            weekdays=list(SERIES_WEEKDAYS),
            from_date=rows[0].block_date,
            to_date=rows[-1].block_date,
        ),
    )
    result.blocks_created += len(rows)
    result.audit_logs_created += 1


# --- Bookings ------------------------------------------------------------------------------


@dataclass(frozen=True)
class _PlannedBooking:
    court: tuple[str, str]
    slot: Slot
    player: User
    status: BookingStatus = BookingStatus.CONFIRMED
    reason: str | None = None


def _plan_bookings(
    times: SeedTimes, players: Sequence[User], slots_of: Callable[[date], list[Slot]]
) -> list[_PlannedBooking]:
    """Every booking the dev seed wants, in booking order (spots go to the earliest first).

    With the seven approved students, every student keeps to one booking per sport per day (the
    default quota; ``CONFIRMED`` and ``NO_SHOW`` count) and never has two bookings at once. The
    no-show slot, the ended slot and yesterday's history can fall on the same day, or the same
    slot, so the players are chosen to keep that true in every case.
    """

    def player(index: int) -> User:
        return players[index % len(players)]

    first, second = times.upcoming
    plan = [
        # Badminton Court 1: 3 of 4 spots taken in the first upcoming slot, all 4 in the next,
        # by seven different players.
        *(_PlannedBooking(COURT_1, first, player(index)) for index in (0, 1, 2)),
        *(_PlannedBooking(COURT_1, second, player(index)) for index in (3, 4, 5, 6)),
        # Table 1: 1 of 2 spots taken, by a player who is on Court 1 only in the second slot.
        _PlannedBooking(TABLE_1, first, player(3)),
        # A slot that started a while ago: staff marked one player a no-show, the other played.
        # Neither has other Table Tennis that day.
        _PlannedBooking(TABLE_1, times.no_show, player(4), BookingStatus.NO_SHOW),
        _PlannedBooking(TABLE_1, times.no_show, player(5)),
        # Cancellations in a slot that has ended (it can be the no-show slot, so other players).
        _PlannedBooking(COURT_2, times.ended, player(0), BookingStatus.CANCELLED_BY_USER),
        _PlannedBooking(
            COURT_2,
            times.ended,
            player(1),
            BookingStatus.CANCELLED_BY_ADMIN,
            ADMIN_CANCEL_REASON,
        ),
    ]
    # History: two players on Badminton Court 2 and one on the Tennis Court on each of the
    # previous days, before the last slot (where yesterday's no-show and cancellations can be).
    for days_ago in range(1, HISTORY_DAYS + 1):
        slots = slots_of(times.today - timedelta(days=days_ago))
        if len(slots) < 3:
            continue
        plan += [
            _PlannedBooking(COURT_2, slots[-3], player(days_ago)),
            _PlannedBooking(COURT_2, slots[-3], player(days_ago + 1)),
            _PlannedBooking(TENNIS_COURT, slots[-2], player(days_ago + 2)),
        ]
    return plan


# Statuses that count towards the daily quota (business rules, Rule 2).
COUNTED_STATUSES: Final = frozenset({BookingStatus.CONFIRMED, BookingStatus.NO_SHOW})


def _overlaps(slot: Slot, other: Slot) -> bool:
    return slot.start < other.end and other.start < slot.end


def _booked_at(slot: Slot, now: datetime) -> datetime:
    """``created_at``: two hours before the slot, and never within the 3-minute undo window."""
    return min(slot.start - timedelta(hours=2), now - timedelta(minutes=30))


async def _ensure_bookings(
    session: AsyncSession,
    now: datetime,
    courts: dict[tuple[str, str], Venue],
    students: Sequence[tuple[StudentSpec, User]],
    no_show_staff: User,
    result: DevSeedResult,
) -> None:
    settings: SystemSettings = await get_system_settings(session)

    def slots_of(day: date) -> list[Slot]:
        return day_slots(
            day,
            opening=settings.opening_time,
            closing=settings.closing_time,
            slot_mins=settings.slot_duration_mins,
            walk_in_cutoff_mins=settings.walk_in_cutoff_mins,
        )

    times = plan_seed_times(
        now,
        opening=settings.opening_time,
        closing=settings.closing_time,
        slot_mins=settings.slot_duration_mins,
        walk_in_cutoff_mins=settings.walk_in_cutoff_mins,
        no_show_after_mins=settings.no_show_after_mins,
    )
    if times is None:
        logger.warning("dev seed: the opening hours give no slots to book; skipped bookings")
        return
    result.booking_day = times.upcoming_day
    if times.upcoming_is_tomorrow:
        logger.info(
            "dev seed: fewer than two slots left today; upcoming bookings use %s",
            times.upcoming_day.isoformat(),
        )

    players = [
        user
        for spec, user in students
        if spec.kind in APPROVED_KINDS
        and user.verification_status == VerificationStatus.APPROVED
        and user.verified_until is not None
        and user.verified_until >= times.upcoming_day
    ]
    if not players:
        logger.warning("dev seed: no approved dev students; skipped bookings")
        return
    plan = _plan_bookings(times, players, slots_of)

    dev_student_ids = [user.id for _, user in students]
    booked_days = set(
        await session.scalars(
            select(Booking.booking_date)
            .where(
                Booking.user_id.in_(dev_student_ids),
                Booking.booking_date.in_(sorted({item.slot.day for item in plan})),
            )
            .distinct()
        )
    )

    taken: dict[tuple[int, datetime], set[int]] = {}
    # Guards on top of the plan: a player is never in two places at once and keeps to one
    # counted booking per sport per day (the default quota).
    busy: dict[uuid.UUID, list[Slot]] = defaultdict(list)
    counted: set[tuple[uuid.UUID, int, date]] = set()
    no_show: Booking | None = None
    skipped = 0
    for item in plan:
        venue = courts.get(item.court)
        counts = item.status in COUNTED_STATUSES
        if (
            item.slot.day in booked_days
            or venue is None
            or any(_overlaps(item.slot, other) for other in busy[item.player.id])
            or (counts and (item.player.id, venue.sport_id, item.slot.day) in counted)
            # Never inside a block (the dev blocks are on other courts).
            or await find_overlapping(session, [venue.id], item.slot.start, item.slot.end)
        ):
            skipped += 1
            continue
        key = (venue.id, item.slot.start)
        if key not in taken:
            taken[key] = await taken_spot_numbers(session, venue.id, item.slot.start, item.slot.end)
        spot = lowest_free_spot(taken[key], venue.capacity)
        if spot is None:
            skipped += 1
            continue
        taken[key].add(spot)
        busy[item.player.id].append(item.slot)
        if counts:
            counted.add((item.player.id, venue.sport_id, item.slot.day))
        booking = Booking(
            user_id=item.player.id,
            venue_id=venue.id,
            sport_id=venue.sport_id,
            booking_date=item.slot.day,
            start_time=item.slot.start,
            end_time=item.slot.end,
            spot_no=spot,
            status=item.status,
            cancellation_reason=item.reason,
            created_at=_booked_at(item.slot, now),
        )
        if item.status is BookingStatus.NO_SHOW:
            # Set together (ck_bookings_no_show_at), no earlier than staff may mark it.
            booking.no_show_at = item.slot.start + timedelta(minutes=settings.no_show_after_mins)
            booking.no_show_by = no_show_staff.id
            no_show = booking
        session.add(booking)
        result.bookings_created += 1
    await session.flush()

    if no_show is not None:
        await add_audit_log(
            session,
            actor_id=no_show_staff.id,
            action=AuditAction.BOOKING_NO_SHOW,
            target_type=AuditTarget.BOOKING,
            target_id=no_show.id,
            before={"status": BookingStatus.CONFIRMED},
            after={"status": BookingStatus.NO_SHOW},
        )
        result.audit_logs_created += 1
    if skipped:
        logger.info(
            "dev seed: skipped %d bookings (date already seeded, court, spot or player taken)",
            skipped,
        )
