/**
 * Mock versions of the server's business rules (docs/03-architecture/booking-engine.md + v2
 * brief) and DB-row → DTO mappers. Shared by all handler files.
 */
import { VERIFICATION_EXPIRED } from '@/lib/cancellationReason';
import { SELF_CANCEL_GRACE_MINS } from '@/lib/constants';
import type {
  AdminStudent,
  Booking,
  Me,
  Quota,
  Slot,
  SlotGrid,
  SlotState,
  BookableSport,
  ProposedUntilSource,
  Sport,
  StaffHomeSummary,
  StaffRef,
  VerificationStatus,
} from '@/lib/api/types';
import { isStaffRole } from '@/lib/api/types';
import { rolePermissions } from '@/auth/permissions';
import { initialsOf } from '@/lib/initials';
import {
  addDays,
  addMinutes,
  hhmmToMinutes,
  istDateTime,
  minutesBetween,
  minutesToHhmm,
  toIstDateString,
  toIstTimeString,
  IST_OFFSET_MINUTES,
} from '@/lib/time';
import { mockNow, mockToday } from './clock';
import { db, type DbBlock, type DbBooking, type DbSport, type DbUser } from './db';

const ts = (iso: string) => Date.parse(iso);

/* ───────────────────────────── Lookups ───────────────────────────── */

export const findUser = (id: string) => db.users.find((u) => u.id === id);
export const findVenue = (id: number) => db.venues.find((v) => v.id === id);
export const findSport = (id: number) => db.sports.find((s) => s.id === id);
export const findProgram = (id: number | null) =>
  id === null ? null : (db.programs.find((p) => p.id === id) ?? null);

/** `GET /sports` item exactly as #50 sends it: active sports with active `{ id, name, capacity }` courts. */
export function bookableSport(sport: DbSport): BookableSport {
  return {
    id: sport.id,
    name: sport.name,
    daily_quota_override: sport.daily_quota_override,
    slot_duration_override: sport.slot_duration_override,
    venues: db.venues
      .filter((v) => v.sport_id === sport.id && v.is_active)
      .sort((a, b) => a.name.localeCompare(b.name))
      .map((v) => ({ id: v.id, name: v.name, capacity: v.capacity })),
  };
}

export function sportWithVenues(sport: DbSport, includeInactive = false): Sport {
  return {
    ...sport,
    venues: db.venues.filter((v) => v.sport_id === sport.id && (includeInactive || v.is_active)),
  };
}

/* ───────────────────────────── Slot generation ───────────────────────────── */

export function effectiveSlotMins(sport: DbSport): number {
  return sport.slot_duration_override ?? db.settings.slot_duration_mins;
}

export function effectiveQuota(sport: DbSport): number {
  return sport.daily_quota_override ?? db.settings.default_daily_quota;
}

/** Deterministic windows [start, end) for a date, incl. a shorter final slot if long enough. */
export function slotWindows(date: string, sport: DbSport): Array<{ start: string; end: string }> {
  const { opening_time, closing_time, walk_in_cutoff_mins } = db.settings;
  const duration = effectiveSlotMins(sport);
  const open = hhmmToMinutes(opening_time);
  const close = hhmmToMinutes(closing_time);
  const windows: Array<{ start: string; end: string }> = [];
  let cursor = open;
  while (cursor + duration <= close) {
    windows.push({
      start: istDateTime(date, minutesToHhmm(cursor)),
      end: istDateTime(date, minutesToHhmm(cursor + duration)),
    });
    cursor += duration;
  }
  if (close - cursor >= walk_in_cutoff_mins && close > cursor) {
    windows.push({
      start: istDateTime(date, minutesToHhmm(cursor)),
      end: istDateTime(date, minutesToHhmm(close)),
    });
  }
  return windows;
}

/** CONFIRMED bookings occupying a venue slot (no-shows and cancellations free the spot). */
export function confirmedInSlot(venueId: number, start: string): DbBooking[] {
  const t = ts(start);
  return db.bookings.filter(
    (b) => b.venue_id === venueId && b.status === 'CONFIRMED' && ts(b.start_time) === t,
  );
}

/** First admin block overlapping [start, end) on the venue. (Mock: the whole slot is closed.) */
export function blockFor(venueId: number, start: string, end: string): DbBlock | undefined {
  const s = ts(start);
  const e = ts(end);
  return db.blocks.find(
    (b) => b.venue_id === venueId && ts(b.start_time) < e && ts(b.end_time) > s,
  );
}

/** Lowest free spot number 1..capacity, or null when full. */
export function nextSpotNo(venueId: number, start: string, capacity: number): number | null {
  const taken = new Set(confirmedInSlot(venueId, start).map((b) => b.spot_no));
  for (let spot = 1; spot <= capacity; spot += 1) if (!taken.has(spot)) return spot;
  return null;
}

/* ───────────────────────────── Quota ───────────────────────────── */

/** Bookings that count toward quota: CONFIRMED and NO_SHOW (business rule 2). */
function countingBookings(userId: string, date: string): DbBooking[] {
  return db.bookings.filter(
    (b) =>
      b.user_id === userId &&
      b.booking_date === date &&
      (b.status === 'CONFIRMED' || b.status === 'NO_SHOW'),
  );
}

export function buildQuota(user: DbUser, date: string): Quota {
  const mine = countingBookings(user.id, date);
  const sports = db.sports
    .filter((s) => s.is_active)
    .map((sport) => {
      const limit = effectiveQuota(sport);
      const used = mine.filter((b) => b.sport_id === sport.id).length;
      return {
        sport_id: sport.id,
        sport_name: sport.name,
        used,
        limit,
        remaining: Math.max(0, limit - used),
      };
    });
  const venues =
    db.settings.quota_scope === 'per_court'
      ? db.venues
          .filter((v) => v.is_active)
          .map((venue) => {
            const sport = findSport(venue.sport_id)!;
            const limit = effectiveQuota(sport);
            const used = mine.filter((b) => b.venue_id === venue.id).length;
            return {
              venue_id: venue.id,
              name: venue.name,
              used,
              limit,
              remaining: Math.max(0, limit - used),
            };
          })
      : [];
  return {
    date,
    quota_scope: db.settings.quota_scope,
    sports,
    venues,
    max_courts_per_day: db.settings.max_courts_per_day,
    courts_used: new Set(mine.map((b) => b.venue_id)).size,
  };
}

/** Has the student used their limit for this venue/sport on this date? */
export function isLimitReached(user: DbUser, venueId: number, date: string): boolean {
  const venue = findVenue(venueId);
  if (!venue) return true;
  const sport = findSport(venue.sport_id)!;
  const mine = countingBookings(user.id, date);
  const limit = effectiveQuota(sport);
  const used =
    db.settings.quota_scope === 'per_court'
      ? mine.filter((b) => b.venue_id === venueId).length
      : mine.filter((b) => b.sport_id === sport.id).length;
  if (used >= limit) return true;
  const maxCourts = db.settings.max_courts_per_day;
  if (maxCourts !== null) {
    const courts = new Set(mine.map((b) => b.venue_id));
    if (!courts.has(venueId) && courts.size >= maxCourts) return true;
  }
  return false;
}

/* ───────────────────────────── Slot grid (per-user state) ───────────────────────────── */

/**
 * Server-side state derivation (brief §1): mine → past → blocked → full → limit → last → open.
 * A slot is "past" once fewer than walk_in_cutoff_mins remain (business rule 3).
 */
/**
 * An instant as the API (Pydantic) writes it: ISO 8601 in IST with the `+05:30` offset, with
 * microseconds only when there are any ("2026-12-12T16:00:00+05:30", "…T14:20:05.123000+05:30").
 */
export function toIstIso(value: string | Date): string {
  const ms = typeof value === 'string' ? Date.parse(value) : value.getTime();
  const shifted = new Date(ms + IST_OFFSET_MINUTES * 60_000).toISOString(); // …T14:20:05.123Z
  const fraction = shifted.slice(20, 23) === '000' ? '' : `.${shifted.slice(20, 23)}000`;
  return `${shifted.slice(0, 19)}${fraction}+05:30`;
}

export function buildSlotGrid(user: DbUser | null, sportId: number, date: string): SlotGrid | null {
  const sport = findSport(sportId);
  if (!sport || !sport.is_active) return null;
  const now = mockNow();
  const isStudent = user?.role === 'student';
  // Courts by name, then id, like the API (#165).
  const venues = db.venues
    .filter((v) => v.sport_id === sportId && v.is_active)
    .sort((a, b) => a.name.localeCompare(b.name) || a.id - b.id);

  return {
    date,
    server_time: toIstIso(now),
    sport_id: sportId,
    venues: venues.map((venue) => ({
      venue_id: venue.id,
      name: venue.name,
      capacity: venue.capacity,
      slots: slotWindows(date, sport).map(({ start, end }): Slot => {
        const confirmed = confirmedInSlot(venue.id, start);
        const myBooking = user ? confirmed.find((b) => b.user_id === user.id) : undefined;
        const block = blockFor(venue.id, start, end);
        const bookedCount = confirmed.length;
        const spotsLeft = Math.max(0, venue.capacity - bookedCount);
        const minutesLeft = minutesBetween(now, end);

        // The API's order (booking-engine.md §1, #165): blocked > mine > past > full > limit >
        // last > open.
        let state: SlotState;
        if (block) state = 'blocked';
        else if (myBooking) state = 'mine';
        else if (minutesLeft < db.settings.walk_in_cutoff_mins) state = 'past';
        else if (spotsLeft === 0) state = 'full';
        else if (isStudent && isLimitReached(user, venue.id, date)) state = 'limit';
        else if (spotsLeft === 1 && venue.capacity > 1) state = 'last';
        else state = 'open';

        return {
          start,
          end,
          capacity: venue.capacity,
          booked_count: bookedCount,
          spots_left: spotsLeft,
          state,
          is_mine: Boolean(myBooking),
          my_booking_id: myBooking?.id ?? null,
          block_reason: block?.reason ?? null,
        };
      }),
    })),
  };
}

/* ───────────────────────────── Self-cancel rules ───────────────────────────── */

/**
 * Rule 6: a student may cancel their own CONFIRMED booking when
 *   - `now < start_time` AND `start_time − now >= self_cancel_cutoff_mins` (a cutoff of 0 means
 *     "any time strictly before the start" — exactly at the start is too late), OR
 *   - within the 3-minute grace after `created_at` (`now − created_at <= 3 min`) while
 *     `now < end_time`, so a walk-in booking made mid-slot can still be undone.
 * `undoUntil` = created_at + 3 min, capped at end_time. A NO_SHOW (or any non-CONFIRMED) booking
 * can't be cancelled — the server answers 400 CANCELLATION_WINDOW_CLOSED.
 */
export function cancelWindow(booking: DbBooking) {
  const { enable_self_cancellation, self_cancel_cutoff_mins } = db.settings;
  const start = new Date(booking.start_time);
  const end = new Date(booking.end_time);
  const undoEnd = addMinutes(booking.created_at, SELF_CANCEL_GRACE_MINS);
  const undoUntil = undoEnd < end ? undoEnd : end;
  const cancelUntil = enable_self_cancellation ? addMinutes(start, -self_cancel_cutoff_mins) : null;
  const now = mockNow();
  const byCutoff = cancelUntil !== null && now < start && now <= cancelUntil;
  const byGrace = now <= undoUntil && now < end;
  const canCancel =
    enable_self_cancellation && booking.status === 'CONFIRMED' && (byCutoff || byGrace);
  return { cancelUntil, undoUntil, canCancel };
}

/* ───────────────────────────── Office cancellations ───────────────────────────── */

/**
 * `cancellation_reason` for every CANCELLED_BY_ADMIN booking (database.md): staff override and
 * blocks store the staff's own words; the other causes store a human-readable sentence (the real
 * API emails the same text), and verification expiry stores the code `VERIFICATION_EXPIRED`.
 */
export const OFFICE_CANCEL_REASON = {
  accessRevoked: 'Your access to book courts was removed by the sports office.',
  idPhotosDeleted: 'Your ID photos were deleted at your request. Send new photos to book again.',
  sportClosed: (sportName: string) => `The sports office closed ${sportName}.`,
  courtClosed: (courtLabel: string) => `The sports office closed ${courtLabel}.`,
  verificationExpired: VERIFICATION_EXPIRED,
} as const;

/** CANCELLED_BY_ADMIN + reason for these bookings (quota is restored by the status change). */
export function cancelByOffice(bookings: DbBooking[], reason: string) {
  for (const booking of bookings) {
    booking.status = 'CANCELLED_BY_ADMIN';
    booking.cancellation_reason = reason;
  }
  return { bookings: bookings.length, students: new Set(bookings.map((b) => b.user_id)).size };
}

/**
 * The daily expiry sweep (booking-engine.md §6): APPROVED students whose `verified_until` is
 * before today become EXPIRED and each CONFIRMED booking dated after `verified_until` is
 * cancelled with reason VERIFICATION_EXPIRED. No email on the expiry day. Idempotent.
 */
export function runExpirySweep(): number {
  const today = mockToday();
  let cancelled = 0;
  for (const user of db.users) {
    if (user.role !== 'student' || user.verified_until === null) continue;
    if (user.verified_until >= today) continue;
    if (user.verification_status === 'APPROVED') user.verification_status = 'EXPIRED';
    if (user.verification_status !== 'EXPIRED') continue;
    const until = user.verified_until;
    cancelled += cancelByOffice(
      db.bookings.filter(
        (b) => b.user_id === user.id && b.status === 'CONFIRMED' && b.booking_date > until,
      ),
      OFFICE_CANCEL_REASON.verificationExpired,
    ).bookings;
  }
  return cancelled;
}

/* ───────────────────────────── DTO mappers ───────────────────────────── */

/**
 * Effective permissions as the server computes them (`permissions_for`), lowercase wire values,
 * sorted as `GET /me` sends them.
 */
export function permissionsFor(user: DbUser): string[] {
  if (!isStaffRole(user.role)) return [];
  return [...rolePermissions(user.role, db.settings.id_approver_roles)].sort();
}

/** `GET /me` (and `POST /auth/google`) body, shaped as in api-design.md. */
export function toMe(user: DbUser): Me {
  const s = db.settings;
  const staff = isStaffRole(user.role);
  const program = findProgram(user.program_id);
  return {
    id: user.id,
    email: user.email,
    full_name: user.full_name ?? user.email,
    role: user.role,
    // The effective status: an approval past verified_until reads EXPIRED before the sweep runs.
    verification_status: staff ? user.verification_status : effectiveStatus(user),
    verified_until: staff ? null : user.verified_until,
    // Only these two keys: GET /me does not send `is_active`.
    program: program ? { id: program.id, name: program.name } : null,
    admission_year: user.admission_year,
    onboarding_complete: staff ? true : user.onboarding_complete,
    settings: {
      opening_time: s.opening_time,
      closing_time: s.closing_time,
      slot_duration_mins: s.slot_duration_mins,
      block_granularity_mins: s.block_granularity_mins,
      max_block_series_days: s.max_block_series_days,
      quota_scope: s.quota_scope,
      max_courts_per_day: s.max_courts_per_day,
      enable_self_cancellation: s.enable_self_cancellation,
      self_cancel_cutoff_mins: s.self_cancel_cutoff_mins,
      advance_booking_days: s.advance_booking_days,
      no_show_after_mins: s.no_show_after_mins,
      default_daily_quota: s.default_daily_quota,
      walk_in_cutoff_mins: s.walk_in_cutoff_mins,
      verification_validity_months: s.verification_validity_months,
    },
    // Every key is always present (MeResponse); students get [] and null for staff-only values.
    permissions: permissionsFor(user),
    id_card_uploaded_at: staff ? null : toIst(user.id_card_uploaded_at),
    rejection:
      !staff && user.verification_status === 'REVOKED'
        ? {
            // Seeded rejections keep only the message; the API falls back to OTHER the same way.
            reason_code: user.rejection_code ?? 'OTHER',
            message: user.rejection_reason ?? '',
            rejected_at: toIst(user.rejected_at),
          }
        : null,
  };
}

export function toBooking(booking: DbBooking): Booking {
  const venue = findVenue(booking.venue_id)!;
  const sport = findSport(booking.sport_id)!;
  // Exactly the fields of the real `BookingOut` (#169), times in IST: no `cancel_until` /
  // `undo_until` / `no_show_at`.
  return {
    id: booking.id,
    user_id: booking.user_id,
    venue_id: venue.id,
    venue_name: venue.name,
    sport_id: sport.id,
    sport_name: sport.name,
    booking_date: booking.booking_date,
    start_time: toIstIso(booking.start_time),
    end_time: toIstIso(booking.end_time),
    status: booking.status,
    spot_no: booking.spot_no,
    cancellation_reason: booking.cancellation_reason,
    created_at: toIstIso(booking.created_at),
    booked_count: confirmedInSlot(venue.id, booking.start_time).length,
    capacity: venue.capacity,
  };
}

/** `YYYY-MM-DD` plus whole calendar months, clamped to the month's last day (31 Aug + 6 = 28 Feb). */
export function addMonths(date: string, months: number): string {
  const [year, month, day] = date.split('-').map(Number);
  const index = month - 1 + months;
  const y = year + Math.floor(index / 12);
  const m = (((index % 12) + 12) % 12) + 1;
  const lastDay = new Date(Date.UTC(y, m, 0)).getUTCDate();
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${y}-${pad(m)}-${pad(Math.min(day, lastDay))}`;
}

/** What approving today would store (ADR-012): today + `verification_validity_months`. */
export function proposedVerifiedUntil(): { date: string; source: ProposedUntilSource } {
  return {
    date: addMonths(mockToday(), db.settings.verification_validity_months),
    source: 'validity_months',
  };
}

/** The effective status: an approval past `verified_until` reads `EXPIRED` (api-design.md). */
export function effectiveStatus(user: DbUser, today = mockToday()): VerificationStatus {
  return user.verification_status === 'APPROVED' &&
    user.verified_until !== null &&
    user.verified_until < today
    ? 'EXPIRED'
    : user.verification_status;
}

/** A staff member named on a student. The seed only keeps the name, so look the id up by it. */
function staffRef(name: string | null): StaffRef | null {
  if (!name) return null;
  const staff = db.users.find((u) => isStaffRole(u.role) && u.full_name === name);
  return { id: staff?.id ?? `staff-${name.toLowerCase().replace(/\W+/g, '-')}`, full_name: name };
}

/** The API sends timestamps in IST (`2026-12-11T14:10:00+05:30`); the seed mixes in UTC ones. */
const toIst = (iso: string | null) =>
  iso === null ? null : istDateTime(toIstDateString(iso), toIstTimeString(iso));

/** One student as `GET /admin/users` lists them (`AdminStudent`; never a stored file path). */
export function toAdminStudent(user: DbUser): AdminStudent {
  const status = effectiveStatus(user);
  const hasPhotos = user.id_card_uploaded_at !== null;
  const photoUrl = (side: 'front' | 'back') =>
    hasPhotos ? `/api/v1/admin/users/${user.id}/id-card/${side}` : null;
  const program = findProgram(user.program_id);
  const proposal = proposedVerifiedUntil();
  return {
    id: user.id,
    email: user.email,
    full_name: user.full_name,
    program: program ? { id: program.id, name: program.name } : null,
    admission_year: user.admission_year,
    verification_status: status,
    verified_until: user.verified_until,
    id_card_uploaded_at: toIst(user.id_card_uploaded_at),
    has_front_photo: hasPhotos,
    has_back_photo: hasPhotos,
    front_photo_url: photoUrl('front'),
    back_photo_url: photoUrl('back'),
    approved_at: toIst(user.approved_at),
    approved_by: staffRef(user.approved_by_name),
    rejection:
      status === 'REVOKED'
        ? {
            // Seeded rejections keep only the message; the API falls back to OTHER the same way.
            reason_code: user.rejection_code ?? 'OTHER',
            message: user.rejection_reason ?? '',
            rejected_at: toIst(user.rejected_at),
            rejected_by: staffRef(user.rejected_by_name),
          }
        : null,
    proposed_verified_until: proposal.date,
    proposed_verified_until_source: proposal.source,
  };
}

export { initialsOf };

/* ───────────────────────────── Staff Home summary ───────────────────────────── */

/** `GET /admin/home` for `user`: cards the role can't act on are left out (api-design.md). */
export function buildStaffHomeSummary(user: DbUser): StaffHomeSummary {
  const now = mockNow();
  const today = mockToday();
  const activeVenues = db.venues.filter((v) => v.is_active);
  const perms = isStaffRole(user.role)
    ? rolePermissions(user.role, db.settings.id_approver_roles)
    : new Set();

  let spotsTotal = 0;
  let spotsBooked = 0;
  let playingNow = 0;
  for (const venue of activeVenues) {
    const sport = findSport(venue.sport_id)!;
    for (const { start, end } of slotWindows(today, sport)) {
      if (blockFor(venue.id, start, end)) continue;
      const booked = confirmedInSlot(venue.id, start).length;
      if (ts(end) > now.getTime()) {
        spotsTotal += venue.capacity;
        spotsBooked += booked;
      }
      if (ts(start) <= now.getTime() && now.getTime() < ts(end)) playingNow += booked;
    }
  }

  // "starting_soon" = games in the next slot (first slot start after now), across all courts.
  const upcoming = activeVenues
    .flatMap((venue) =>
      slotWindows(today, findSport(venue.sport_id)!).map((w) => ({ venue, ...w })),
    )
    .filter((w) => ts(w.start) > now.getTime() && !blockFor(w.venue.id, w.start, w.end));
  const nextStart = upcoming.map((w) => w.start).sort((a, b) => ts(a) - ts(b))[0];
  const startingSoon = nextStart
    ? upcoming
        .filter((w) => ts(w.start) === ts(nextStart))
        .map((w) => ({
          venue_id: w.venue.id,
          name: w.venue.name,
          sport_name: findSport(w.venue.sport_id)!.name,
          start: w.start,
          end: w.end,
          booked_count: confirmedInSlot(w.venue.id, w.start).length,
          capacity: w.venue.capacity,
        }))
        .filter((g) => g.booked_count > 0)
    : [];

  const todays = db.bookings.filter((b) => b.booking_date === today);
  const summary: StaffHomeSummary = {
    starting_soon: startingSoon,
    today: {
      bookings_today: todays.filter((b) => b.status === 'CONFIRMED' || b.status === 'NO_SHOW')
        .length,
      players_on_court_now: playingNow,
      no_shows_today: todays.filter((b) => b.status === 'NO_SHOW').length,
      spots_free_today: Math.max(0, spotsTotal - spotsBooked),
    },
    server_time: now.toISOString(),
  };

  if (perms.has('review_ids')) {
    const waiting = db.users.filter(
      (u) => u.role === 'student' && u.onboarding_complete && u.verification_status === 'PENDING',
    );
    summary.ids_waiting = waiting.length;
    summary.oldest_id_waiting_since =
      waiting.map((u) => u.id_card_uploaded_at ?? u.created_at).sort()[0] ?? null;
  }

  if (perms.has('block_courts')) {
    // Group block rows that share a series/date/time into one "block" for the card.
    const groups = new Map<string, DbBlock[]>();
    for (const b of db.blocks.filter(
      (b) => ts(b.end_time) > now.getTime() && b.block_date <= addDays(today, 7),
    )) {
      const key = `${b.recurrence_group_id ?? b.id}|${b.start_time}`;
      groups.set(key, [...(groups.get(key) ?? []), b]);
    }
    summary.upcoming_blocks = [...groups.values()]
      .sort((a, b) => ts(a[0].start_time) - ts(b[0].start_time))
      .slice(0, 3)
      .map((rows) => ({
        id: rows[0].id,
        venue_names: rows.map((r) => {
          const v = findVenue(r.venue_id)!;
          return `${findSport(v.sport_id)!.name} ${v.name}`;
        }),
        start_time: rows[0].start_time,
        end_time: rows[0].end_time,
        reason: rows[0].reason,
      }));
  }

  return summary;
}
