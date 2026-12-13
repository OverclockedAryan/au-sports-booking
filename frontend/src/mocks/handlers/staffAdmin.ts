/**
 * Super-admin configuration (api-design.md "Block Courts", "Booking Rules, Courts & Spots,
 * Programmes", "Staff & Roles", "Activity Log"). Owner: the blocks / venues / programs / staff /
 * settings / audit pages.
 *
 * Guards: requireStaff('<PERMISSION>') → 403 FORBIDDEN_ROLE, checkCsrf(request) on mutations,
 * an Activity log row (with before/after in `details`) after every mutation.
 *
 * Decisions from the docs being merged (api-design.md "theirs"):
 * - Closing a court or a sport (is_active=false) auto-cancels its future CONFIRMED bookings
 *   (CANCELLED_BY_ADMIN with a reason naming the closure) and emails those students.
 * - Adding a court under an inactive sport is refused (409 SPORT_INACTIVE).
 * - Block previews (POST /admin/blocks/preview, PATCH /admin/blocks/{id} with confirm=false)
 *   write nothing and report overlapping blocks (`can_create` / `can_update`, `block_conflicts`).
 * - A block that overlaps another block on the same court is refused (409 SLOT_UNAVAILABLE —
 *   the real DB has an exclusion constraint).
 * - Duplicate sport / court / programme names → 409 DUPLICATE_RESOURCE.
 */
import { http, HttpResponse } from 'msw';
import type {
  AddStaffInput,
  AffectedBooking,
  AuditEntry,
  Block,
  BlockConflict,
  BlockInput,
  BlockPreview,
  BlockUpdateInput,
  BlockUpdatePreview,
  DeactivationPreview,
  Program,
  Settings,
  SettingsPatch,
  Sport,
  SportInput,
  StaffMember,
  StaffRole,
  UpdateStaffInput,
  Venue,
  VenueInput,
  Weekday,
} from '@/lib/api/types';
import { isStaffRole, STAFF_ROLES } from '@/lib/api/types';
import { AU_EMAIL_DOMAIN } from '@/lib/constants';
import {
  addDays,
  formatDate,
  formatTimeRange,
  hhmmToMinutes,
  istDateTime,
  istWeekday,
  toIstDateString,
  toIstTimeString,
} from '@/lib/time';
import { mockNow, mockToday } from '../clock';
import {
  db,
  logAudit,
  newId,
  type DbBlock,
  type DbBooking,
  type DbSport,
  type DbUser,
} from '../db';
import {
  cancelByOffice,
  findProgram,
  findSport,
  findUser,
  findVenue,
  OFFICE_CANCEL_REASON,
} from '../rules';
import { api, apiError, checkCsrf, paginate, readJson } from '../utils';
import { requireAdmin as requireStaff } from './adminGuard';

/* ───────────────────────────── Helpers ───────────────────────────── */

const ts = (iso: string) => Date.parse(iso);
const nowMs = () => mockNow().getTime();
const sameName = (a: string, b: string) => a.trim().toLowerCase() === b.trim().toLowerCase();
const HHMM = /^([01]\d|2[0-3]):[0-5]\d$/;
const ISO_DATE = /^\d{4}-\d{2}-\d{2}$/;
const ROLE_LABEL: Record<StaffRole, string> = {
  super_admin: 'Super admin',
  reception_admin: 'Reception admin',
  view_only: 'View only',
};
const WEEKDAY_SHORT = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];

function audit(
  user: DbUser,
  action: string,
  targetType: string,
  targetId: string | number,
  summary: string,
  details: AuditEntry['details'] = {},
) {
  logAudit({
    actor_id: user.id,
    actor_name: user.full_name ?? user.email,
    action_type: action,
    target_type: targetType,
    target_id: String(targetId),
    summary,
    details,
    created_at: mockNow().toISOString(),
  });
}

const nameOf = (user: DbUser) => user.full_name ?? user.email;

function validation(message: string) {
  return apiError(422, 'VALIDATION_ERROR', message);
}

function venueLabel(venue: Venue): string {
  return `${findSport(venue.sport_id)?.name ?? 'Unknown sport'} ${venue.name}`;
}

/** Future CONFIRMED bookings on a court (what closing it would cancel). */
function upcomingBookings(venueId: number): DbBooking[] {
  const now = nowMs();
  return db.bookings.filter(
    (b) => b.venue_id === venueId && b.status === 'CONFIRMED' && ts(b.end_time) > now,
  );
}

function toAdminVenue(venue: Venue): Venue {
  return { ...venue, maintenance_note: venue.maintenance_note ?? null };
}

/** `?preview=true` answer: what closing would auto-cancel, nothing saved. */
function deactivationPreview(bookings: DbBooking[]): DeactivationPreview {
  return {
    affected_bookings_count: bookings.length,
    affected_students_count: new Set(bookings.map((b) => b.user_id)).size,
  };
}

const isPreview = (request: Request) => new URL(request.url).searchParams.get('preview') === 'true';

function toAdminSport(sport: DbSport): Sport {
  return {
    ...sport,
    venues: db.venues.filter((v) => v.sport_id === sport.id).map(toAdminVenue),
  };
}

function plural(n: number, one: string, many = `${one}s`) {
  return `${n} ${n === 1 ? one : many}`;
}

function optionalCount(value: unknown, field: string): Response | null {
  if (value === undefined || value === null) return null;
  if (typeof value !== 'number' || !Number.isInteger(value) || value < 1) {
    return validation(`${field} must be a whole number of 1 or more.`);
  }
  return null;
}

/* ───────────────────────────── Blocks ───────────────────────────── */

function toBlock(row: DbBlock): Block {
  const venue = findVenue(row.venue_id);
  const start = ts(row.start_time);
  const end = ts(row.end_time);
  const cancelled = db.bookings.filter(
    (b) =>
      b.venue_id === row.venue_id &&
      b.status === 'CANCELLED_BY_ADMIN' &&
      b.cancellation_reason === row.reason &&
      ts(b.start_time) < end &&
      ts(b.end_time) > start,
  );
  return {
    id: row.id,
    venue_id: row.venue_id,
    recurrence_group_id: row.recurrence_group_id,
    block_date: row.block_date,
    start_time: row.start_time,
    end_time: row.end_time,
    reason: row.reason,
    created_at: row.created_at,
    venue_name: venue?.name ?? 'Unknown court',
    sport_name: venue ? (findSport(venue.sport_id)?.name ?? '') : '',
    created_by_name: row.created_by_name,
    cancelled_students_count: new Set(cancelled.map((b) => b.user_id)).size,
  };
}

function checkTimes(start: unknown, end: unknown): Response | null {
  if (
    typeof start !== 'string' ||
    typeof end !== 'string' ||
    !HHMM.test(start) ||
    !HHMM.test(end)
  ) {
    return validation('Pick a start and an end time.');
  }
  if (hhmmToMinutes(start) >= hhmmToMinutes(end)) {
    return validation('The end time must be after the start time.');
  }
  const step = db.settings.block_granularity_mins;
  if (hhmmToMinutes(start) % step !== 0 || hhmmToMinutes(end) % step !== 0) {
    return validation(`Times must be on ${step}-minute steps (for example 4:00 or 4:${step}).`);
  }
  return null;
}

/** The dates a block input covers, or an error response. */
function resolveDates(input: Partial<BlockInput>): string[] | Response {
  const today = mockToday();
  if (Array.isArray(input.dates)) {
    const dates = [...new Set(input.dates)].filter((d) => ISO_DATE.test(d)).sort();
    if (dates.length === 0) return apiError(400, 'INVALID_BLOCK_RANGE', 'Pick at least one day.');
    if (dates[0] < today) {
      return apiError(400, 'INVALID_BLOCK_RANGE', "A block can't start in the past.");
    }
    return dates;
  }
  const rec = input.recurrence;
  if (!rec || !ISO_DATE.test(rec.from_date ?? '') || !ISO_DATE.test(rec.to_date ?? '')) {
    return validation('Pick the first day (and the last day for a repeating block).');
  }
  if (rec.from_date < today) {
    return apiError(400, 'INVALID_BLOCK_RANGE', "The first day can't be in the past.");
  }
  if (rec.to_date < rec.from_date) {
    return apiError(400, 'INVALID_BLOCK_RANGE', 'The last day is before the first day.');
  }
  const max = db.settings.max_block_series_days;
  const span = (ts(`${rec.to_date}T00:00:00Z`) - ts(`${rec.from_date}T00:00:00Z`)) / 86_400_000 + 1;
  if (span > max) {
    return apiError(
      400,
      'INVALID_BLOCK_RANGE',
      `A repeating block can last up to ${max} days (about ${Math.round(max / 30.4)} months). Pick an earlier last day.`,
    );
  }
  const weekdays = new Set(rec.weekdays ?? []);
  if (weekdays.size === 0) return validation('Pick at least one day of the week.');
  const dates: string[] = [];
  for (let d = rec.from_date; d <= rec.to_date; d = addDays(d, 1)) {
    if (weekdays.has(istWeekday(istDateTime(d, '12:00')) as Weekday)) dates.push(d);
  }
  if (dates.length === 0) {
    return apiError(
      400,
      'INVALID_BLOCK_RANGE',
      "Those days of the week don't fall between the first and the last day.",
    );
  }
  return dates;
}

function checkVenues(ids: unknown): Venue[] | Response {
  if (!Array.isArray(ids) || ids.length === 0) return validation('Pick at least one court.');
  const venues: Venue[] = [];
  for (const id of new Set(ids as number[])) {
    const venue = findVenue(Number(id));
    if (!venue) return apiError(404, 'NOT_FOUND', "We couldn't find one of those courts.");
    venues.push(venue);
  }
  return venues;
}

function overlappingBlock(
  venueId: number,
  date: string,
  start: string,
  end: string,
  excludeIds: ReadonlySet<string> = new Set(),
): DbBlock | undefined {
  const s = ts(istDateTime(date, start));
  const e = ts(istDateTime(date, end));
  return db.blocks.find(
    (b) =>
      !excludeIds.has(b.id) && b.venue_id === venueId && ts(b.start_time) < e && ts(b.end_time) > s,
  );
}

function toConflict(row: DbBlock): BlockConflict {
  return {
    block_id: row.id,
    venue_id: row.venue_id,
    block_date: row.block_date,
    start_time: row.start_time,
    end_time: row.end_time,
    reason: row.reason,
  };
}

/** Existing blocks that would overlap these court/day rows (one entry per clashing block). */
function blockConflicts(
  targets: Array<{ venueId: number; date: string }>,
  start: string,
  end: string,
  excludeIds: ReadonlySet<string> = new Set(),
): BlockConflict[] {
  const found = new Map<string, DbBlock>();
  for (const { venueId, date } of targets) {
    const clash = overlappingBlock(venueId, date, start, end, excludeIds);
    if (clash) found.set(clash.id, clash);
  }
  return [...found.values()].sort((a, b) => ts(a.start_time) - ts(b.start_time)).map(toConflict);
}

function overlapError(venue: Venue, clash: DbBlock) {
  return apiError(
    409,
    'SLOT_UNAVAILABLE',
    `${venueLabel(venue)} already has a block on ${formatDate(clash.block_date)}, ` +
      `${formatTimeRange(clash.start_time, clash.end_time)} ("${clash.reason}"). ` +
      'Two blocks on the same court can’t overlap — change the time or edit that block instead.',
  );
}

/** Future CONFIRMED bookings a block on these courts/days/times would cancel. */
function affectedBookings(
  venueIds: number[],
  dates: string[],
  start: string,
  end: string,
): DbBooking[] {
  const now = nowMs();
  const dateSet = new Set(dates);
  return db.bookings
    .filter((b) => {
      if (b.status !== 'CONFIRMED' || !venueIds.includes(b.venue_id)) return false;
      if (!dateSet.has(b.booking_date) || ts(b.end_time) <= now) return false;
      return (
        ts(b.start_time) < ts(istDateTime(b.booking_date, end)) &&
        ts(b.end_time) > ts(istDateTime(b.booking_date, start))
      );
    })
    .sort((a, b) => ts(a.start_time) - ts(b.start_time));
}

function toAffected(b: DbBooking): AffectedBooking {
  const user = findUser(b.user_id);
  return {
    booking_id: b.id,
    user_id: b.user_id,
    full_name: user?.full_name ?? user?.email ?? 'Unknown student',
    venue_id: b.venue_id,
    start_time: b.start_time,
    end_time: b.end_time,
  };
}

function toPreview(
  bookings: DbBooking[],
): Pick<BlockPreview, 'affected_bookings_count' | 'affected_students_count' | 'bookings'> {
  return {
    affected_bookings_count: bookings.length,
    affected_students_count: new Set(bookings.map((b) => b.user_id)).size,
    bookings: bookings.map(toAffected),
  };
}

/** Block rows a PATCH/DELETE with `scope` acts on (series = the group's rows not yet over). */
function scopedRows(row: DbBlock, scope: string | null): DbBlock[] {
  if (scope !== 'series' || !row.recurrence_group_id) return [row];
  const now = nowMs();
  return db.blocks.filter(
    (b) =>
      b.recurrence_group_id === row.recurrence_group_id &&
      (b.id === row.id || ts(b.end_time) > now),
  );
}

function describeBlock(venues: Venue[], dates: string[], input: Partial<BlockInput>) {
  const courts = venues.map(venueLabel).join(', ');
  const time = `${input.start_time}–${input.end_time}`;
  if (input.recurrence) {
    const days = [...input.recurrence.weekdays]
      .sort()
      .map((d) => WEEKDAY_SHORT[d])
      .join(', ');
    return `${courts}, every ${days} ${time} from ${formatDate(dates[0])} until ${formatDate(dates[dates.length - 1])}`;
  }
  return `${courts} on ${dates.map((d) => formatDate(d)).join(', ')}, ${time}`;
}

/* ───────────────────────────── Staff ───────────────────────────── */

function toStaffMember(user: DbUser): StaffMember {
  return {
    id: user.id,
    email: user.email,
    full_name: user.full_name,
    role: user.role as StaffRole,
    last_sign_in_at: user.last_sign_in_at,
    created_at: user.created_at,
  };
}

/** Would `target` leaving the Super admin role leave no signed-in Super admin? */
function isLastSuperAdmin(target: DbUser): boolean {
  if (target.role !== 'super_admin') return false;
  return !db.users.some(
    (u) => u.id !== target.id && u.role === 'super_admin' && u.last_sign_in_at !== null,
  );
}

function lastSuperAdminError() {
  return apiError(
    409,
    'LAST_SUPER_ADMIN',
    'This would leave no Super admin. Make someone else a Super admin first.',
  );
}

/* ───────────────────────────── Settings ───────────────────────────── */

const SETTING_LABELS: Partial<Record<keyof Settings, string>> = {
  opening_time: 'Courts open from',
  closing_time: 'Courts close at',
  slot_duration_mins: 'Each booking lasts',
  block_granularity_mins: 'Block times step',
  max_block_series_days: 'Longest repeating block',
  quota_scope: 'Daily limit counts',
  default_daily_quota: 'Bookings per student per day',
  max_courts_per_day: 'Different courts per day',
  walk_in_cutoff_mins: 'Late booking cutoff',
  enable_self_cancellation: 'Students can cancel',
  self_cancel_cutoff_mins: 'Free cancel until',
  advance_booking_days: 'Days ahead students can book',
  no_show_after_mins: 'No-show can be marked after',
  id_approver_roles: 'Who approves new students',
  verification_validity_months: 'Approved access lasts',
  academic_year_end_month: 'Academic year ends (month)',
  academic_year_end_day: 'Academic year ends (day)',
  expiry_reminder_days: 'Reminder before access ends',
};

function settingsError(next: Settings): string | null {
  const intIn = (v: unknown, min: number, max: number) =>
    typeof v === 'number' && Number.isInteger(v) && v >= min && v <= max;
  if (!HHMM.test(next.opening_time) || !HHMM.test(next.closing_time)) {
    return 'Opening and closing times must look like 08:00.';
  }
  if (next.opening_time >= next.closing_time) return 'Opening time must be before closing time.';
  if (!intIn(next.slot_duration_mins, 15, 240)) return 'A booking must last 15 to 240 minutes.';
  if (hhmmToMinutes(next.closing_time) - hhmmToMinutes(next.opening_time) < next.slot_duration_mins)
    return 'The courts must be open for at least one booking.';
  if (![5, 10, 15, 30, 60].includes(next.block_granularity_mins))
    return 'Block times can step by 5, 10, 15, 30 or 60 minutes.';
  if (!intIn(next.max_block_series_days, 1, 366))
    return 'A repeating block can last 1 to 366 days.';
  if (next.quota_scope !== 'per_sport' && next.quota_scope !== 'per_court')
    return 'The daily limit must count per sport or per court.';
  if (!intIn(next.default_daily_quota, 1, 20))
    return 'Each student must be able to book at least once a day.';
  if (next.max_courts_per_day !== null && !intIn(next.max_courts_per_day, 1, 20))
    return 'The courts-per-day limit must be 1 or more (or no limit).';
  if (!intIn(next.walk_in_cutoff_mins, 0, next.slot_duration_mins))
    return 'The late booking cutoff must be shorter than a booking.';
  if (!intIn(next.self_cancel_cutoff_mins, 0, 24 * 60)) return 'Cancel times cannot be negative.';
  if (!intIn(next.advance_booking_days, 0, 14)) return 'Students can book 0 to 14 days ahead.';
  if (!intIn(next.no_show_after_mins, 0, next.slot_duration_mins - 1))
    return 'A no-show must be markable before the booking ends.';
  if (
    next.verification_validity_months !== null &&
    !intIn(next.verification_validity_months, 1, 60)
  )
    return 'Approved access must last 1 to 60 months (or be left not set).';
  if ((next.academic_year_end_month === null) !== (next.academic_year_end_day === null))
    return 'Set both the day and the month the academic year ends, or neither.';
  if (next.academic_year_end_month !== null && next.academic_year_end_day !== null) {
    const days = new Date(Date.UTC(2025, next.academic_year_end_month, 0)).getUTCDate();
    if (!intIn(next.academic_year_end_month, 1, 12) || !intIn(next.academic_year_end_day, 1, days))
      return 'That academic year end date does not exist.';
  }
  if (!intIn(next.expiry_reminder_days, 1, 120)) return 'Reminders can go 1 to 120 days ahead.';
  if (
    !Array.isArray(next.id_approver_roles) ||
    !next.id_approver_roles.includes('super_admin') ||
    next.id_approver_roles.some((r) => r !== 'super_admin' && r !== 'reception_admin')
  )
    return 'ID approvers must include Super admin and may add Reception admin.';
  return null;
}

/* ───────────────────────────── Handlers ───────────────────────────── */

export const staffAdminHandlers = [
  /* ── Booking rules (owner: settings page · AD08) ─────────────────────────────────────── */
  /** [SA] Read the booking rules. */
  http.get(api('/admin/settings'), () => {
    const user = requireStaff('manage_setup');
    if (user instanceof Response) return user;
    return HttpResponse.json(db.settings);
  }),

  /** [SA] Live-update the rules. 400 INVALID_SETTINGS; warns about bookings made under old hours. */
  http.patch(api('/admin/settings'), async ({ request }) => {
    const csrf = checkCsrf(request);
    if (csrf) return csrf;
    const user = requireStaff('manage_setup');
    if (user instanceof Response) return user;
    const patch = await readJson<SettingsPatch>(request);
    const known = Object.keys(SETTING_LABELS);
    const changes = Object.fromEntries(
      Object.entries(patch).filter(([key]) => known.includes(key)),
    ) as SettingsPatch;
    const next: Settings = { ...db.settings, ...changes };
    const error = settingsError(next);
    if (error) return apiError(400, 'INVALID_SETTINGS', error);

    const changedKeys = (Object.keys(changes) as (keyof Settings)[]).filter(
      (key) => JSON.stringify(db.settings[key]) !== JSON.stringify(next[key]),
    );
    const warnings: string[] = [];
    if (
      changedKeys.some((k) => ['opening_time', 'closing_time', 'slot_duration_mins'].includes(k))
    ) {
      const today = mockToday();
      const later = db.bookings.filter(
        (b) => b.booking_date === today && b.status === 'CONFIRMED' && ts(b.end_time) > nowMs(),
      ).length;
      if (later > 0) {
        warnings.push(
          `${plural(later, 'booking')} later today ${later === 1 ? 'was' : 'were'} made with the old times. ` +
            'They stay as booked; the new times apply from the next booking.',
        );
      }
    }
    if (changedKeys.length === 0) return HttpResponse.json({ settings: db.settings, warnings });

    const before: Record<string, unknown> = Object.fromEntries(
      changedKeys.map((k) => [k, db.settings[k]]),
    );
    const after: Record<string, unknown> = Object.fromEntries(changedKeys.map((k) => [k, next[k]]));
    // Schedule changes keep the complete before/after operating hours and when they take effect,
    // so historical utilisation can rebuild each day's windows (database.md audit_logs).
    const scheduleKeys = ['opening_time', 'closing_time', 'slot_duration_mins'] as const;
    const scheduleChanged = changedKeys.some((k) =>
      (scheduleKeys as readonly string[]).includes(k),
    );
    if (scheduleChanged) {
      for (const k of scheduleKeys) {
        before[k] = db.settings[k];
        after[k] = next[k];
      }
    }
    db.settings = { ...next, updated_by_name: user.full_name, updated_at: mockNow().toISOString() };
    audit(
      user,
      'SETTINGS_UPDATED',
      'settings',
      1,
      `${nameOf(user)} changed ${plural(changedKeys.length, 'booking rule')}: ${changedKeys
        .map((k) => SETTING_LABELS[k] ?? k)
        .join(', ')}.`,
      { before, after, ...(scheduleChanged ? { effective_at: mockNow().toISOString() } : {}) },
    );
    return HttpResponse.json({ settings: db.settings, warnings });
  }),

  /* ── Courts & spots (owner: venues page · AD07, AM11) ─────────────────────────────────── */
  /** [SA] All sports with all courts (incl. closed), plus what closing each would cancel. */
  http.get(api('/admin/sports'), () => {
    const user = requireStaff('manage_setup');
    if (user instanceof Response) return user;
    return HttpResponse.json(db.sports.map(toAdminSport));
  }),

  http.post(api('/admin/sports'), async ({ request }) => {
    const csrf = checkCsrf(request);
    if (csrf) return csrf;
    const user = requireStaff('manage_setup');
    if (user instanceof Response) return user;
    const input = await readJson<Partial<SportInput>>(request);
    const name = input.name?.trim() ?? '';
    if (!name) return validation('Give the sport a name.');
    if (db.sports.some((s) => sameName(s.name, name))) {
      return apiError(409, 'DUPLICATE_RESOURCE', `There is already a sport called "${name}".`);
    }
    const bad =
      optionalCount(input.daily_quota_override, 'The daily limit') ??
      optionalCount(input.slot_duration_override, 'The booking length');
    if (bad) return bad;
    const sport: DbSport = {
      id: Math.max(0, ...db.sports.map((s) => s.id)) + 1,
      name,
      is_active: input.is_active ?? true,
      daily_quota_override: input.daily_quota_override ?? null,
      slot_duration_override: input.slot_duration_override ?? null,
    };
    db.sports.push(sport);
    audit(user, 'SPORT_CREATED', 'sport', sport.id, `${nameOf(user)} added the sport ${name}.`, {
      after: { name, is_active: sport.is_active },
    });
    return HttpResponse.json(toAdminSport(sport), { status: 201 });
  }),

  /** [SA] Rename / overrides / open-close. Closing auto-cancels future bookings on all its courts. */
  http.patch(api('/admin/sports/:id'), async ({ request, params }) => {
    const csrf = checkCsrf(request);
    if (csrf) return csrf;
    const user = requireStaff('manage_setup');
    if (user instanceof Response) return user;
    const sport = findSport(Number(params.id));
    if (!sport) return apiError(404, 'NOT_FOUND', "We couldn't find that sport.");
    const input = await readJson<Partial<SportInput>>(request);
    const sportBookings = () =>
      db.venues.filter((v) => v.sport_id === sport.id).flatMap((v) => upcomingBookings(v.id));
    if (isPreview(request)) {
      return HttpResponse.json(
        deactivationPreview(sport.is_active && input.is_active === false ? sportBookings() : []),
      );
    }
    if (input.name !== undefined) {
      const name = input.name.trim();
      if (!name) return validation('Give the sport a name.');
      if (db.sports.some((s) => s.id !== sport.id && sameName(s.name, name))) {
        return apiError(409, 'DUPLICATE_RESOURCE', `There is already a sport called "${name}".`);
      }
    }
    const bad =
      optionalCount(input.daily_quota_override, 'The daily limit') ??
      optionalCount(input.slot_duration_override, 'The booking length');
    if (bad) return bad;

    const before: Record<string, unknown> = {};
    const after: Record<string, unknown> = {};
    for (const key of [
      'name',
      'daily_quota_override',
      'slot_duration_override',
      'is_active',
    ] as const) {
      if (input[key] === undefined) continue;
      const value = key === 'name' ? input.name!.trim() : input[key];
      if (sport[key] !== value) {
        before[key] = sport[key];
        after[key] = value;
      }
    }
    let cancelled = { bookings: 0, students: 0 };
    if (sport.is_active && input.is_active === false) {
      cancelled = cancelByOffice(sportBookings(), OFFICE_CANCEL_REASON.sportClosed(sport.name));
    }
    Object.assign(sport, after);
    if (Object.keys(after).length) {
      const summary =
        after.is_active === false
          ? `${nameOf(user)} closed ${sport.name} for new bookings (${plural(cancelled.bookings, 'booking')} cancelled, ${plural(cancelled.students, 'student')} emailed).`
          : after.is_active === true
            ? `${nameOf(user)} opened ${sport.name} for bookings.`
            : `${nameOf(user)} changed the sport ${sport.name}.`;
      audit(user, 'SPORT_UPDATED', 'sport', sport.id, summary, {
        before,
        after,
        ...(cancelled.bookings ? { cancelled_bookings: cancelled.bookings } : {}),
      });
    }
    return HttpResponse.json(toAdminSport(sport));
  }),

  http.post(api('/admin/venues'), async ({ request }) => {
    const csrf = checkCsrf(request);
    if (csrf) return csrf;
    const user = requireStaff('manage_setup');
    if (user instanceof Response) return user;
    const input = await readJson<Partial<VenueInput>>(request);
    const sport = findSport(Number(input.sport_id));
    if (!sport) return validation('Pick the sport this court is for.');
    if (!sport.is_active) {
      return apiError(
        409,
        'SPORT_INACTIVE',
        'This sport is closed. Open the sport first, then add or reopen its courts.',
      );
    }
    const name = input.name?.trim() ?? '';
    if (!name) return validation('Give the court a name.');
    if (db.venues.some((v) => v.sport_id === sport.id && sameName(v.name, name))) {
      return apiError(
        409,
        'DUPLICATE_RESOURCE',
        `There is already a court called "${name}" in ${sport.name}.`,
      );
    }
    const capacity = Number(input.capacity ?? 1);
    if (!Number.isInteger(capacity) || capacity < 1) {
      return validation('Players per time slot must be a whole number of 1 or more.');
    }
    const venue: Venue = {
      id: Math.max(0, ...db.venues.map((v) => v.id)) + 1,
      sport_id: sport.id,
      name,
      capacity,
      is_active: input.is_active ?? true,
      maintenance_note: input.maintenance_note?.trim() || null,
    };
    db.venues.push(venue);
    audit(
      user,
      'VENUE_CREATED',
      'venue',
      venue.id,
      `${nameOf(user)} added ${venueLabel(venue)} (${capacity === 1 ? 'whole court' : `${capacity} spots`}).`,
      { after: { name, capacity, is_active: venue.is_active } },
    );
    return HttpResponse.json(toAdminVenue(venue), { status: 201 });
  }),

  /** [SA] Rename, capacity (new bookings only), note, open/close (closing auto-cancels + emails). */
  http.patch(api('/admin/venues/:id'), async ({ request, params }) => {
    const csrf = checkCsrf(request);
    if (csrf) return csrf;
    const user = requireStaff('manage_setup');
    if (user instanceof Response) return user;
    const venue = findVenue(Number(params.id));
    if (!venue) return apiError(404, 'NOT_FOUND', "We couldn't find that court.");
    const input = await readJson<Partial<VenueInput>>(request);
    if (isPreview(request)) {
      return HttpResponse.json(
        deactivationPreview(
          venue.is_active && input.is_active === false ? upcomingBookings(venue.id) : [],
        ),
      );
    }
    const next: Venue = { ...venue };
    if (input.name !== undefined) {
      const name = input.name.trim();
      if (!name) return validation('Give the court a name.');
      if (
        db.venues.some(
          (v) => v.id !== venue.id && v.sport_id === venue.sport_id && sameName(v.name, name),
        )
      ) {
        return apiError(
          409,
          'DUPLICATE_RESOURCE',
          `There is already a court called "${name}" in ${findSport(venue.sport_id)?.name ?? 'this sport'}.`,
        );
      }
      next.name = name;
    }
    if (input.capacity !== undefined) {
      if (!Number.isInteger(input.capacity) || input.capacity < 1) {
        return validation('Players per time slot must be a whole number of 1 or more.');
      }
      next.capacity = input.capacity;
    }
    if (input.is_active !== undefined) next.is_active = input.is_active;
    if (input.maintenance_note !== undefined) {
      next.maintenance_note = input.maintenance_note?.trim().slice(0, 60) || null;
    }

    const before: Record<string, unknown> = {};
    const after: Record<string, unknown> = {};
    for (const key of ['name', 'capacity', 'is_active', 'maintenance_note'] as const) {
      if ((venue[key] ?? null) !== (next[key] ?? null)) {
        before[key] = venue[key] ?? null;
        after[key] = next[key] ?? null;
      }
    }
    const label = venueLabel(venue);
    let cancelled = { bookings: 0, students: 0 };
    if (venue.is_active && next.is_active === false) {
      cancelled = cancelByOffice(
        upcomingBookings(venue.id),
        OFFICE_CANCEL_REASON.courtClosed(label),
      );
    }
    Object.assign(venue, next);

    if (Object.keys(after).length) {
      const parts: string[] = [];
      if ('name' in after) parts.push(`renamed ${label} to ${venue.name}`);
      if ('capacity' in after) {
        const words = (n: unknown) => (n === 1 ? 'a whole court' : `${String(n)} spots`);
        parts.push(`changed ${label} from ${words(before.capacity)} to ${words(after.capacity)}`);
      }
      if (after.is_active === false) {
        parts.push(
          `closed ${label} for new bookings (${plural(cancelled.bookings, 'booking')} cancelled, ${plural(cancelled.students, 'student')} emailed)`,
        );
      }
      if (after.is_active === true) parts.push(`opened ${label} for bookings`);
      if ('maintenance_note' in after) {
        const note = next.maintenance_note;
        parts.push(note ? `noted "${note}" on ${label}` : `cleared the note on ${label}`);
      }
      audit(user, 'VENUE_UPDATED', 'venue', venue.id, `${nameOf(user)} ${parts.join(' and ')}.`, {
        before,
        after,
        ...(cancelled.bookings ? { cancelled_bookings: cancelled.bookings } : {}),
      });
    }
    return HttpResponse.json(toAdminVenue(venue));
  }),

  /* ── Programmes (owner: programs page) ──────────────────────────────────────────────── */
  http.get(api('/admin/programs'), () => {
    const user = requireStaff('manage_setup');
    if (user instanceof Response) return user;
    return HttpResponse.json(db.programs);
  }),

  http.post(api('/admin/programs'), async ({ request }) => {
    const csrf = checkCsrf(request);
    if (csrf) return csrf;
    const user = requireStaff('manage_setup');
    if (user instanceof Response) return user;
    const input = await readJson<Partial<Program>>(request);
    const name = input.name?.trim() ?? '';
    if (!name) return validation('Give the programme a name.');
    if (db.programs.some((p) => sameName(p.name, name))) {
      return apiError(409, 'DUPLICATE_RESOURCE', `There is already a programme called "${name}".`);
    }
    const years = Number(input.duration_years);
    if (!Number.isInteger(years) || years < 1 || years > 10) {
      return validation('A programme lasts 1 to 10 years.');
    }
    const program: Program = {
      id: Math.max(0, ...db.programs.map((p) => p.id)) + 1,
      name,
      duration_years: years,
      is_active: input.is_active ?? true,
    };
    db.programs.push(program);
    audit(
      user,
      'PROGRAM_CREATED',
      'program',
      program.id,
      `${nameOf(user)} added the programme ${name} (${plural(years, 'year')}).`,
      {
        after: { name, duration_years: years },
      },
    );
    return HttpResponse.json(program, { status: 201 });
  }),

  http.patch(api('/admin/programs/:id'), async ({ request, params }) => {
    const csrf = checkCsrf(request);
    if (csrf) return csrf;
    const user = requireStaff('manage_setup');
    if (user instanceof Response) return user;
    const program = findProgram(Number(params.id));
    if (!program) return apiError(404, 'NOT_FOUND', "We couldn't find that programme.");
    const input = await readJson<Partial<Program>>(request);
    const next: Program = { ...program };
    if (input.name !== undefined) {
      const name = input.name.trim();
      if (!name) return validation('Give the programme a name.');
      if (db.programs.some((p) => p.id !== program.id && sameName(p.name, name))) {
        return apiError(
          409,
          'DUPLICATE_RESOURCE',
          `There is already a programme called "${name}".`,
        );
      }
      next.name = name;
    }
    if (input.duration_years !== undefined) {
      if (
        !Number.isInteger(input.duration_years) ||
        input.duration_years < 1 ||
        input.duration_years > 10
      ) {
        return validation('A programme lasts 1 to 10 years.');
      }
      next.duration_years = input.duration_years;
    }
    if (input.is_active !== undefined) next.is_active = input.is_active;
    const before: Record<string, unknown> = {};
    const after: Record<string, unknown> = {};
    for (const key of ['name', 'duration_years', 'is_active'] as const) {
      if (program[key] !== next[key]) {
        before[key] = program[key];
        after[key] = next[key];
      }
    }
    Object.assign(program, next);
    if (Object.keys(after).length) {
      audit(
        user,
        'PROGRAM_UPDATED',
        'program',
        program.id,
        `${nameOf(user)} changed the programme ${program.name}.`,
        {
          before,
          after,
        },
      );
    }
    return HttpResponse.json(program);
  }),

  /* ── Block courts (owner: blocks page · AD04, AM07, AM08, AM09) ─────────────────────── */
  /** [SA, RA] Blocks, optionally for one court and a date range. */
  http.get(api('/admin/blocks'), ({ request }) => {
    const user = requireStaff('block_courts');
    if (user instanceof Response) return user;
    const p = new URL(request.url).searchParams;
    const venueId = p.get('venue_id') ? Number(p.get('venue_id')) : null;
    const from = p.get('from_date');
    const to = p.get('to_date');
    const rows = db.blocks
      .filter(
        (b) =>
          (venueId === null || b.venue_id === venueId) &&
          (!from || b.block_date >= from) &&
          (!to || b.block_date <= to),
      )
      .sort((a, b) => ts(a.start_time) - ts(b.start_time) || a.venue_id - b.venue_id);
    return HttpResponse.json(rows.map(toBlock));
  }),

  /**
   * [SA, RA] Clash check. Reason is not required here.
   * TODO(contract): api-design.md doesn't say whether the preview needs a reason; the UI sends
   * whatever has been typed so far (possibly empty).
   */
  http.post(api('/admin/blocks/preview'), async ({ request }) => {
    const csrf = checkCsrf(request);
    if (csrf) return csrf;
    const user = requireStaff('block_courts');
    if (user instanceof Response) return user;
    const input = await readJson<Partial<BlockInput>>(request);
    const venues = checkVenues(input.venue_ids);
    if (venues instanceof Response) return venues;
    const times = checkTimes(input.start_time, input.end_time);
    if (times) return times;
    const dates = resolveDates(input);
    if (dates instanceof Response) return dates;
    const bookings = affectedBookings(
      venues.map((v) => v.id),
      dates,
      input.start_time!,
      input.end_time!,
    );
    const conflicts = blockConflicts(
      venues.flatMap((v) => dates.map((date) => ({ venueId: v.id, date }))),
      input.start_time!,
      input.end_time!,
    );
    const preview: BlockPreview = {
      ...toPreview(bookings),
      can_create: conflicts.length === 0,
      block_conflicts: conflicts,
    };
    return HttpResponse.json(preview);
  }),

  /** [SA, RA] Create blocks: cancels every overlapping spot (+ email); overlapping blocks → 409. */
  http.post(api('/admin/blocks'), async ({ request }) => {
    const csrf = checkCsrf(request);
    if (csrf) return csrf;
    const user = requireStaff('block_courts');
    if (user instanceof Response) return user;
    const input = await readJson<Partial<BlockInput>>(request);
    const venues = checkVenues(input.venue_ids);
    if (venues instanceof Response) return venues;
    const times = checkTimes(input.start_time, input.end_time);
    if (times) return times;
    const reason = input.reason?.trim() ?? '';
    if (!reason) return validation('Write the reason students will see.');
    if (reason.length > 120) return validation('Keep the reason under 120 characters.');
    const dates = resolveDates(input);
    if (dates instanceof Response) return dates;
    const start = input.start_time!;
    const end = input.end_time!;

    for (const venue of venues) {
      for (const date of dates) {
        const clash = overlappingBlock(venue.id, date, start, end);
        if (clash) return overlapError(venue, clash);
      }
    }

    // TODO(contract): the docs give a recurrence_group_id to recurring blocks only; the mock also
    // groups multi-court / multi-day blocks so "the whole set" can be edited or removed together.
    const groupId = input.recurrence || venues.length * dates.length > 1 ? newId('rg') : null;
    const createdAt = mockNow().toISOString();
    const rows: DbBlock[] = venues.flatMap((venue) =>
      dates.map((date) => ({
        id: newId('blk'),
        venue_id: venue.id,
        recurrence_group_id: groupId,
        recurrence: input.recurrence ?? null,
        block_date: date,
        start_time: istDateTime(date, start),
        end_time: istDateTime(date, end),
        reason,
        created_by_name: nameOf(user),
        created_at: createdAt,
      })),
    );
    const cancelled = cancelByOffice(
      affectedBookings(
        venues.map((v) => v.id),
        dates,
        start,
        end,
      ),
      reason,
    );
    db.blocks.push(...rows);
    audit(
      user,
      'BLOCK_CREATED',
      'block',
      groupId ?? rows[0].id,
      `${nameOf(user)} closed ${describeBlock(venues, dates, input)} for "${reason}" (${plural(cancelled.bookings, 'booking')} cancelled, ${plural(cancelled.students, 'student')} emailed).`,
      {
        after: {
          reason,
          start_time: start,
          end_time: end,
          days: dates.length,
          courts: venues.length,
        },
      },
    );
    return HttpResponse.json(rows.map(toBlock), { status: 201 });
  }),

  /**
   * [SA, RA] Change time/reason of one block or its whole series. `confirm` false (default) = preview
   * only (`can_update`, `block_conflicts`, affected bookings); `confirm: true` saves and cancels
   * the newly overlapped spots.
   */
  http.patch(api('/admin/blocks/:id'), async ({ request, params }) => {
    const csrf = checkCsrf(request);
    if (csrf) return csrf;
    const user = requireStaff('block_courts');
    if (user instanceof Response) return user;
    const row = db.blocks.find((b) => b.id === params.id);
    if (!row)
      return apiError(404, 'NOT_FOUND', "We couldn't find that block. It may have been removed.");
    const scope = new URL(request.url).searchParams.get('scope');
    const input = await readJson<BlockUpdateInput>(request);
    const start = input.start_time ?? toIstTimeString(row.start_time);
    const end = input.end_time ?? toIstTimeString(row.end_time);
    const times = checkTimes(start, end);
    if (times) return times;
    const reason = input.reason !== undefined ? input.reason.trim() : row.reason;
    if (!reason) return validation('Write the reason students will see.');
    if (reason.length > 120) return validation('Keep the reason under 120 characters.');

    const targets = scopedRows(row, scope);
    const targetIds = new Set(targets.map((t) => t.id));
    if (input.confirm !== true) {
      const bookings = targets.flatMap((t) =>
        affectedBookings([t.venue_id], [t.block_date], start, end),
      );
      const conflicts = blockConflicts(
        targets.map((t) => ({ venueId: t.venue_id, date: t.block_date })),
        start,
        end,
        targetIds,
      );
      const preview: BlockUpdatePreview = {
        ...toPreview(bookings),
        can_update: conflicts.length === 0,
        block_conflicts: conflicts,
      };
      return HttpResponse.json(preview);
    }
    for (const target of targets) {
      const clash = overlappingBlock(target.venue_id, target.block_date, start, end, targetIds);
      if (clash) return overlapError(findVenue(target.venue_id)!, clash);
    }
    const before = {
      start_time: toIstTimeString(row.start_time),
      end_time: toIstTimeString(row.end_time),
      reason: row.reason,
    };
    let cancelledBookings: DbBooking[] = [];
    for (const target of targets) {
      target.start_time = istDateTime(target.block_date, start);
      target.end_time = istDateTime(target.block_date, end);
      target.reason = reason;
      cancelledBookings = cancelledBookings.concat(
        affectedBookings([target.venue_id], [target.block_date], start, end),
      );
    }
    const cancelled = cancelByOffice(cancelledBookings, reason);
    const venue = findVenue(row.venue_id)!;
    audit(
      user,
      'BLOCK_UPDATED',
      'block',
      row.recurrence_group_id && scope === 'series' ? row.recurrence_group_id : row.id,
      `${nameOf(user)} changed the block on ${venueLabel(venue)}${targets.length > 1 ? ` (${plural(targets.length, 'day')})` : ` on ${formatDate(row.block_date)}`} to ${start}–${end} "${reason}"${cancelled.bookings ? ` (${plural(cancelled.bookings, 'booking')} cancelled)` : ''}.`,
      { before, after: { start_time: start, end_time: end, reason } },
    );
    return HttpResponse.json(targets.map(toBlock));
  }),

  /** [SA, RA] Remove one block or the rest of its series. Cancelled bookings stay cancelled. */
  http.delete(api('/admin/blocks/:id'), ({ request, params }) => {
    const csrf = checkCsrf(request);
    if (csrf) return csrf;
    const user = requireStaff('block_courts');
    if (user instanceof Response) return user;
    const row = db.blocks.find((b) => b.id === params.id);
    if (!row)
      return apiError(404, 'NOT_FOUND', "We couldn't find that block. It may have been removed.");
    const scope = new URL(request.url).searchParams.get('scope');
    const targets = new Set(scopedRows(row, scope).map((t) => t.id));
    db.blocks = db.blocks.filter((b) => !targets.has(b.id));
    const venue = findVenue(row.venue_id)!;
    audit(
      user,
      'BLOCK_REMOVED',
      'block',
      row.recurrence_group_id && scope === 'series' ? row.recurrence_group_id : row.id,
      `${nameOf(user)} removed the "${row.reason}" block on ${venueLabel(venue)}${targets.size > 1 ? ` (${plural(targets.size, 'block')})` : ` on ${formatDate(row.block_date)}`}.`,
      {
        before: {
          reason: row.reason,
          start_time: toIstTimeString(row.start_time),
          end_time: toIstTimeString(row.end_time),
        },
      },
    );
    return new HttpResponse(null, { status: 204 });
  }),

  /* ── Staff & roles (owner: staff page · AD05, AD06) ─────────────────────────────────── */
  http.get(api('/admin/staff'), () => {
    const user = requireStaff('manage_staff');
    if (user instanceof Response) return user;
    const order = (role: string) => STAFF_ROLES.indexOf(role as StaffRole);
    const staff = db.users
      .filter((u) => isStaffRole(u.role))
      .sort(
        (a, b) =>
          order(a.role) - order(b.role) ||
          (a.full_name ?? a.email).localeCompare(b.full_name ?? b.email),
      );
    return HttpResponse.json(staff.map(toStaffMember));
  }),

  /** [SA] Add by AU email; role defaults to View only. 403 DOMAIN_RESTRICTED, 409 ALREADY_STAFF. */
  http.post(api('/admin/staff'), async ({ request }) => {
    const csrf = checkCsrf(request);
    if (csrf) return csrf;
    const user = requireStaff('manage_staff');
    if (user instanceof Response) return user;
    const input = await readJson<Partial<AddStaffInput>>(request);
    const email = input.email?.trim().toLowerCase() ?? '';
    if (!/^[^\s@]+@[^\s@]+$/.test(email)) return validation('Enter their email address.');
    if (!email.endsWith(`@${AU_EMAIL_DOMAIN}`)) {
      return apiError(403, 'DOMAIN_RESTRICTED', `Only @${AU_EMAIL_DOMAIN} accounts can be added.`);
    }
    const role = input.role ?? 'view_only';
    if (!STAFF_ROLES.includes(role)) return validation('Pick one of the three roles.');
    const existing = db.users.find((u) => u.email.toLowerCase() === email);
    if (existing && isStaffRole(existing.role)) {
      return apiError(409, 'ALREADY_STAFF', `${email} is already on the staff list.`);
    }
    let member: DbUser;
    if (existing) {
      existing.role = role;
      member = existing;
    } else {
      member = {
        id: newId('u'),
        email,
        full_name: null,
        role,
        verification_status: 'APPROVED',
        onboarding_complete: true,
        program_id: null,
        admission_year: null,
        verified_until: null,
        rejection_reason: null,
        rejected_at: null,
        rejected_by_name: null,
        id_card_uploaded_at: null,
        is_resubmission: false,
        approved_by_name: null,
        approved_at: null,
        created_at: mockNow().toISOString(),
        last_sign_in_at: null,
      };
      db.users.push(member);
    }
    audit(
      user,
      'STAFF_ADDED',
      'staff',
      member.id,
      `${nameOf(user)} added ${email} as ${ROLE_LABEL[role]}.`,
      {
        after: { role },
      },
    );
    return HttpResponse.json(toStaffMember(member), { status: 201 });
  }),

  /** [SA] Change role. 409 LAST_SUPER_ADMIN if no signed-in Super admin would remain. */
  http.patch(api('/admin/staff/:id'), async ({ request, params }) => {
    const csrf = checkCsrf(request);
    if (csrf) return csrf;
    const user = requireStaff('manage_staff');
    if (user instanceof Response) return user;
    const target = findUser(String(params.id));
    if (!target || !isStaffRole(target.role)) {
      return apiError(404, 'NOT_FOUND', "We couldn't find that staff member.");
    }
    const input = await readJson<Partial<UpdateStaffInput>>(request);
    if (!input.role || !STAFF_ROLES.includes(input.role))
      return validation('Pick one of the three roles.');
    const before = target.role;
    if (before === input.role) return HttpResponse.json(toStaffMember(target));
    if (input.role !== 'super_admin' && isLastSuperAdmin(target)) return lastSuperAdminError();
    target.role = input.role;
    audit(
      user,
      'STAFF_ROLE_CHANGED',
      'staff',
      target.id,
      `${nameOf(user)} changed ${nameOf(target)} from ${ROLE_LABEL[before]} to ${ROLE_LABEL[input.role]}.`,
      { before: { role: before }, after: { role: input.role } },
    );
    return HttpResponse.json(toStaffMember(target));
  }),

  /** [SA] Remove staff access (back to a student account; unused pre-created rows are deleted). */
  http.delete(api('/admin/staff/:id'), ({ request, params }) => {
    const csrf = checkCsrf(request);
    if (csrf) return csrf;
    const user = requireStaff('manage_staff');
    if (user instanceof Response) return user;
    const target = findUser(String(params.id));
    if (!target || !isStaffRole(target.role)) {
      return apiError(404, 'NOT_FOUND', "We couldn't find that staff member.");
    }
    if (isLastSuperAdmin(target)) return lastSuperAdminError();
    const before = target.role;
    if (target.last_sign_in_at === null) {
      db.users = db.users.filter((u) => u.id !== target.id);
    } else {
      target.role = 'student';
      target.verification_status = 'PENDING';
      target.onboarding_complete = false;
    }
    audit(
      user,
      'STAFF_REMOVED',
      'staff',
      target.id,
      `${nameOf(user)} removed ${nameOf(target)} from staff (was ${ROLE_LABEL[before]}).`,
      {
        before: { role: before },
        after: { role: 'student' },
      },
    );
    return new HttpResponse(null, { status: 204 });
  }),

  /* ── Activity log (owner: audit page) ───────────────────────────────────────────────── */
  http.get(api('/admin/audit-logs'), ({ request }) => {
    const user = requireStaff('view_audit_log');
    if (user instanceof Response) return user;
    const p = new URL(request.url).searchParams;
    const actor = p.get('actor_id');
    const actions = p.getAll('action_type').filter(Boolean);
    const from = p.get('from_date');
    const to = p.get('to_date');
    const rows = db.audit
      .filter((row) => {
        const date = toIstDateString(row.created_at);
        return (
          (!actor || row.actor_id === actor) &&
          (actions.length === 0 || actions.includes(row.action_type)) &&
          (!from || date >= from) &&
          (!to || date <= to)
        );
      })
      .sort((a, b) => ts(b.created_at) - ts(a.created_at));
    const page = Math.max(1, Number(p.get('page') ?? 1) || 1);
    const pageSize = Math.min(100, Math.max(1, Number(p.get('page_size') ?? 25)));
    return HttpResponse.json(paginate(rows, page, pageSize));
  }),
];
