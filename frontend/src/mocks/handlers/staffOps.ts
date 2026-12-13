/**
 * Staff day-to-day operations (api-design.md "Home & Numbers", "Today & Bookings", "ID Checks",
 * "History"). Implemented here: GET /admin/home (it also feeds the ID checks badge), the Today
 * board + rosters + booking overrides, and the ID checks endpoints (`/admin/users*`).
 * History & analytics are left to the History page agent (see the TODO section at the end).
 *
 * Guards: requireStaff('<PERMISSION>') (src/auth/permissions.ts) → 403 FORBIDDEN_ROLE;
 * checkCsrf(request) on mutations; logAudit({...}) after every staff mutation.
 * Time: mockNow() / mockToday(). Error envelope: apiError(status, code, message).
 */
import { http, HttpResponse } from 'msw';
import type {
  BookingOverrideInput,
  BulkApproveInput,
  BulkApproveResult,
  RosterCourt,
  RosterPlayer,
  RosterSlot,
  SlotRoster,
  TodayBoard,
  AdminStudentList,
  StudentListStatus,
  UpdateVerificationInput,
  RejectionCode,
  Venue,
  VerificationStatus,
} from '@/lib/api/types';
import {
  addDays,
  addMinutes,
  formatLongDate,
  formatTime,
  istDateTime,
  toIstDateString,
  toIstTimeString,
} from '@/lib/time';
import {
  cleanReason,
  REJECT_REASONS,
  visibleLength,
} from '@/features/verifications/verificationModel';
import { mockNow, mockToday } from '../clock';
import { db, idCardSvg, logAudit, type DbBooking, type DbUser } from '../db';
import {
  blockFor,
  buildStaffHomeSummary,
  cancelByOffice,
  confirmedInSlot,
  effectiveStatus,
  findProgram,
  findSport,
  findUser,
  findVenue,
  nextSpotNo,
  OFFICE_CANCEL_REASON,
  proposedVerifiedUntil,
  slotWindows,
  toAdminStudent,
  toBooking,
} from '../rules';
import { api, apiError, checkCsrf, paginate, readJson, requireStaff } from '../utils';

const ts = (iso: string) => Date.parse(iso);
const DATE_RE = /^\d{4}-\d{2}-\d{2}$/;

/** ISO timestamp with the IST offset (same style as the seed: `2026-12-11T14:10:00+05:30`). */
function toIstIso(value: Date | string): string {
  return istDateTime(toIstDateString(value), toIstTimeString(value));
}

function actorName(user: DbUser): string {
  return user.full_name ?? user.email;
}

/* ───────────────────────────── Today board helpers ───────────────────────────── */

/** CONFIRMED + NO_SHOW bookings in a slot, in booking order (cancelled ones are not listed). */
function playersInSlot(venueId: number, start: string): DbBooking[] {
  const t = ts(start);
  return db.bookings
    .filter(
      (b) =>
        b.venue_id === venueId &&
        ts(b.start_time) === t &&
        (b.status === 'CONFIRMED' || b.status === 'NO_SHOW'),
    )
    .sort((a, b) => ts(a.created_at) - ts(b.created_at));
}

function toRosterPlayer(booking: DbBooking): RosterPlayer {
  const student = findUser(booking.user_id);
  return {
    booking_id: booking.id,
    user_id: booking.user_id,
    full_name: student?.full_name ?? student?.email ?? 'Unknown student',
    email: student?.email ?? '',
    program: findProgram(student?.program_id ?? null),
    admission_year: student?.admission_year ?? null,
    status: booking.status === 'NO_SHOW' ? 'NO_SHOW' : 'CONFIRMED',
    no_show_at: booking.no_show_at,
    created_at: booking.created_at,
  };
}

function rosterSlot(venue: Venue, start: string, end: string): RosterSlot {
  const booked = confirmedInSlot(venue.id, start).length;
  const block = blockFor(venue.id, start, end);
  return {
    start,
    end,
    capacity: venue.capacity,
    booked_count: booked,
    spots_left: Math.max(0, venue.capacity - booked),
    block_reason: block?.reason ?? null,
    no_show_allowed_from: toIstIso(addMinutes(start, db.settings.no_show_after_mins)),
    players: playersInSlot(venue.id, start).map(toRosterPlayer),
  };
}

/** Active courts, plus closed courts that still hold bookings on `date` (closing never cancels). */
function boardVenues(date: string, sportId: number | null): Venue[] {
  return db.venues
    .filter((v) => sportId === null || v.sport_id === sportId)
    .filter((v) => {
      if (!findSport(v.sport_id)?.is_active) return false;
      if (v.is_active) return true;
      return db.bookings.some(
        (b) =>
          b.venue_id === v.id &&
          b.booking_date === date &&
          (b.status === 'CONFIRMED' || b.status === 'NO_SHOW'),
      );
    })
    .sort((a, b) => a.sport_id - b.sport_id || a.name.localeCompare(b.name) || a.id - b.id);
}

function rosterCourt(venue: Venue, date: string): RosterCourt {
  const sport = findSport(venue.sport_id)!;
  return {
    venue_id: venue.id,
    name: venue.name,
    sport_id: sport.id,
    sport_name: sport.name,
    capacity: venue.capacity,
    slots: slotWindows(date, sport).map(({ start, end }) => rosterSlot(venue, start, end)),
  };
}

/* ───────────────────────────── ID check helpers ───────────────────────────── */

/*
 * ID checks: which endpoints the real API has (the mock serves all of them, in the API's shapes,
 * so the page needs no change when the `idChecks` mock area is switched off under #84):
 *
 * | Endpoint                                      | Real API                          |
 * | GET /admin/users, GET /admin/users/{id}       | on main (#159, #180)              |
 * | GET /admin/users/{id}/id-card/{side}          | on main (#161)                    |
 * | PATCH /admin/users/{id}/status APPROVED       | on main (#162)                    |
 * | PATCH /admin/users/{id}/status REVOKED reject | PR #163 (waiting students only)   |
 * | PATCH .../status REVOKED, stop access         | not built (#42): mock only        |
 * | POST /admin/users/bulk-approve                | not built (#41): mock only        |
 * | PATCH /admin/users/{id}/verification          | not built (#42): mock only        |
 * | DELETE /admin/users/{id}/id-card              | not built (#44): mock only        |
 */

const LIST_STATUSES: readonly StudentListStatus[] = [
  'PENDING',
  'APPROVED',
  'REVOKED',
  'EXPIRED',
  'ALL',
];

/** The ID check waiting queue: PENDING students who finished onboarding (both photos on file). */
const isWaiting = (u: DbUser) =>
  u.role === 'student' && u.verification_status === 'PENDING' && u.onboarding_complete;

function findStudent(id: unknown): DbUser | undefined {
  const user = findUser(String(id));
  return user?.role === 'student' ? user : undefined;
}

/** Cancel a student's CONFIRMED bookings that match `when` (admin cancellation with a reason). */
function cancelStudentBookings(
  userId: string,
  when: (b: DbBooking) => boolean,
  reason: string,
): number {
  return cancelByOffice(
    db.bookings.filter((b) => b.user_id === userId && b.status === 'CONFIRMED' && when(b)),
    reason,
  ).bookings;
}

/** The approver saw other photos than the ones on file now (compared as instants, as the API does). */
function photosChanged(student: DbUser, seen: string | null | undefined): boolean {
  if (seen === undefined || seen === null) return false;
  const current = student.id_card_uploaded_at;
  return current === null || Date.parse(current) !== Date.parse(seen);
}

function approveStudent(student: DbUser, until: string, actor: DbUser): void {
  const before = {
    verification_status: student.verification_status,
    verified_until: student.verified_until,
  };
  student.verification_status = 'APPROVED';
  student.verified_until = until;
  student.approved_by_name = actorName(actor);
  student.approved_at = toIstIso(mockNow());
  student.rejection_reason = null;
  student.rejection_code = null;
  student.rejected_at = null;
  student.rejected_by_name = null;
  student.is_resubmission = false;
  logAudit({
    actor_id: actor.id,
    actor_name: actorName(actor),
    action_type: 'ID_APPROVED',
    target_type: 'user',
    target_id: student.id,
    summary: `${actorName(actor)} approved ${student.full_name}'s ID (access until ${formatLongDate(until)}).`,
    details: { before, after: { verification_status: 'APPROVED', verified_until: until } },
  });
  // The real API also queues the approval email here (business rule 7).
}

const notAStudent = () => apiError(404, 'NOT_FOUND', 'Student not found.');
const invalid = (message: string) => apiError(422, 'VALIDATION_ERROR', message);

/** An ISO 8601 date-time with a UTC offset (`Z` or `+05:30`), as Pydantic's `AwareDatetime`. */
function isAwareDateTime(value: unknown): value is string {
  return (
    typeof value === 'string' &&
    /[T ]\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:\d{2})$/i.test(value) &&
    !Number.isNaN(Date.parse(value))
  );
}

/** A real calendar day written `YYYY-MM-DD` (not 2027-02-30 or 2027-13-01), as Pydantic's `date`. */
function isRealDate(value: unknown): value is string {
  if (typeof value !== 'string' || !DATE_RE.test(value)) return false;
  const parsed = new Date(`${value}T00:00:00Z`);
  return !Number.isNaN(parsed.getTime()) && parsed.toISOString().slice(0, 10) === value;
}

/**
 * A typed `verified_until` must be a real date (else `422 VALIDATION_ERROR`, as the API's body
 * parsing does) from today to 10 years ahead, else `400 VERIFICATION_EXPIRY_REQUIRED` (#148: the
 * code now only means "picked date out of range").
 */
function expiryOutOfRange(until: unknown): Response | null {
  if (!isRealDate(until)) return invalid('Use a YYYY-MM-DD date.');
  const today = mockToday();
  const latest = `${Number(today.slice(0, 4)) + 10}${today.slice(4)}`;
  if (until >= today && until <= latest) return null;
  return apiError(
    400,
    'VERIFICATION_EXPIRY_REQUIRED',
    'Pick an expiry date from today to 10 years ahead.',
  );
}

/* ───────────────────────────── Handlers ───────────────────────────── */

export const staffOpsHandlers = [
  /* ── Home (owner: staff-home page · AD01, AD10, AM01) ─────────────────────────────────── */
  /** [All staff] — ids_waiting only for ID approvers, upcoming_blocks only for roles with block_courts. */
  http.get(api('/admin/home'), () => {
    const user = requireStaff('view_dashboard');
    if (user instanceof Response) return user;
    return HttpResponse.json(buildStaffHomeSummary(user));
  }),

  /* ── Today & bookings (owner: today page · AD02, AD11, AM02, AM03, AM12) ───────────────── */
  /** [All staff] Today board: every court and slot with its players. */
  http.get(api('/admin/bookings/today'), ({ request }) => {
    const user = requireStaff('view_bookings');
    if (user instanceof Response) return user;
    const url = new URL(request.url);
    const date = url.searchParams.get('date') || mockToday();
    const sportParam = url.searchParams.get('sport_id');
    const sportId = sportParam ? Number(sportParam) : null;
    const board: TodayBoard = {
      date,
      server_time: mockNow().toISOString(),
      venues: boardVenues(date, sportId).map((v) => rosterCourt(v, date)),
    };
    return HttpResponse.json(board);
  }),

  /** [All staff] Roster for one court and slot. */
  http.get(api('/admin/bookings/roster'), ({ request }) => {
    const user = requireStaff('view_bookings');
    if (user instanceof Response) return user;
    const url = new URL(request.url);
    const venue = findVenue(Number(url.searchParams.get('venue_id')));
    const start = url.searchParams.get('start') ?? '';
    if (!venue) return apiError(404, 'NOT_FOUND', 'Court not found.');
    const sport = findSport(venue.sport_id)!;
    const window = Number.isNaN(ts(start))
      ? undefined
      : slotWindows(toIstDateString(start), sport).find((w) => ts(w.start) === ts(start));
    if (!window) return apiError(404, 'NOT_FOUND', 'There is no slot at that time.');
    const roster: SlotRoster = {
      ...rosterSlot(venue, window.start, window.end),
      venue_id: venue.id,
      name: venue.name,
      sport_name: sport.name,
    };
    return HttpResponse.json(roster);
  }),

  /** [SA, RA] NO_SHOW | UNDO_NO_SHOW | CANCEL (booking-engine.md §4). */
  http.post(api('/admin/bookings/:id/override'), async ({ request, params }) => {
    const csrf = checkCsrf(request);
    if (csrf) return csrf;
    const user = requireStaff('manage_bookings');
    if (user instanceof Response) return user;
    const body = await readJson<Partial<BookingOverrideInput>>(request);
    const booking = db.bookings.find((b) => b.id === String(params.id));
    if (!booking) return apiError(404, 'NOT_FOUND', 'Booking not found.');

    const now = mockNow();
    const venue = findVenue(booking.venue_id)!;
    const sport = findSport(booking.sport_id)!;
    const studentName = findUser(booking.user_id)?.full_name ?? 'a player';
    const where = `${sport.name} ${venue.name} (${formatTime(booking.start_time)})`;
    const actor = actorName(user);

    // Each action rechecks the booking's status (the real API locks the row): if a student's
    // self-cancel or another staff action got there first, the loser gets 400 INVALID_OVERRIDE.
    switch (body.action) {
      case 'NO_SHOW': {
        if (booking.status !== 'CONFIRMED' || booking.booking_date !== mockToday()) {
          return apiError(
            400,
            'INVALID_OVERRIDE',
            "Only today's confirmed bookings can be marked as no-show. Refresh to see the latest.",
          );
        }
        const note = typeof body.reason === 'string' ? body.reason.trim() : '';
        const allowedFrom = addMinutes(booking.start_time, db.settings.no_show_after_mins);
        if (now < allowedFrom) {
          return apiError(
            400,
            'NO_SHOW_TOO_EARLY',
            `A no-show can be marked from ${formatTime(allowedFrom)}.`,
            { no_show_allowed_from: toIstIso(allowedFrom) },
          );
        }
        booking.status = 'NO_SHOW';
        booking.no_show_at = toIstIso(now);
        booking.no_show_by_name = actor;
        logAudit({
          actor_id: user.id,
          actor_name: actor,
          action_type: 'BOOKING_NO_SHOW',
          target_type: 'booking',
          target_id: booking.id,
          summary: `${actor} marked ${studentName} as no-show on ${where}.`,
          details: {
            ...(note ? { reason: note } : {}),
            before: { status: 'CONFIRMED' },
            after: { status: 'NO_SHOW' },
          },
        });
        break;
      }
      case 'UNDO_NO_SHOW': {
        if (booking.status !== 'NO_SHOW' || now >= new Date(booking.end_time)) {
          return apiError(
            400,
            'INVALID_OVERRIDE',
            'A no-show can only be undone while the game is still running.',
          );
        }
        if (
          confirmedInSlot(venue.id, booking.start_time).some((b) => b.user_id === booking.user_id)
        ) {
          return apiError(
            409,
            'ALREADY_BOOKED_THIS_SLOT',
            'This player already has another spot at this time.',
          );
        }
        const spot = nextSpotNo(venue.id, booking.start_time, venue.capacity);
        if (spot === null) {
          return apiError(
            409,
            'SLOT_FULL',
            "That spot has been taken, so the no-show can't be undone.",
          );
        }
        booking.status = 'CONFIRMED';
        booking.spot_no = spot;
        booking.no_show_at = null;
        booking.no_show_by_name = null;
        logAudit({
          actor_id: user.id,
          actor_name: actor,
          action_type: 'BOOKING_NO_SHOW_UNDONE',
          target_type: 'booking',
          target_id: booking.id,
          summary: `${actor} undid the no-show for ${studentName} on ${where}.`,
          details: { before: { status: 'NO_SHOW' }, after: { status: 'CONFIRMED' } },
        });
        break;
      }
      case 'CANCEL': {
        const reason = typeof body.reason === 'string' ? body.reason.trim() : '';
        if (!reason) {
          return apiError(400, 'INVALID_OVERRIDE', 'A reason is required to cancel a booking.');
        }
        if (booking.status !== 'CONFIRMED' || new Date(booking.end_time) <= now) {
          return apiError(
            400,
            'INVALID_OVERRIDE',
            'This booking can no longer be cancelled. Refresh to see the latest.',
          );
        }
        booking.status = 'CANCELLED_BY_ADMIN';
        booking.cancellation_reason = reason;
        logAudit({
          actor_id: user.id,
          actor_name: actor,
          action_type: 'BOOKING_CANCELLED_BY_STAFF',
          target_type: 'booking',
          target_id: booking.id,
          summary: `${actor} cancelled ${studentName}'s booking on ${where}: ${reason}`,
          details: {
            reason,
            before: { status: 'CONFIRMED' },
            after: { status: 'CANCELLED_BY_ADMIN' },
          },
        });
        // The real API also restores the quota and queues the admin-cancellation email.
        break;
      }
      default:
        return apiError(400, 'INVALID_OVERRIDE', 'Unknown override action.');
    }
    return HttpResponse.json(toBooking(booking));
  }),

  /* ── ID checks (owner: verifications page · AD03, AM04, AM05, AM06) ───────────────────── */
  /**
   * [ID approvers] Students by status / search / expiring soon, paginated like the real API
   * (`{ items, total, page, page_size, waiting_count, oldest_waiting_since }`).
   * PENDING = the waiting queue (onboarding finished), oldest first.
   */
  http.get(api('/admin/users'), ({ request }) => {
    const user = requireStaff('review_ids');
    if (user instanceof Response) return user;
    const url = new URL(request.url);
    const status = (url.searchParams.get('status') ?? 'PENDING') as StudentListStatus;
    const rawQ = url.searchParams.get('q');
    const q = rawQ?.trim().toLowerCase();
    const withinRaw = url.searchParams.get('expiring_within_days');
    const within = withinRaw === null ? null : Number(withinRaw);
    const page = Number(url.searchParams.get('page') ?? 1);
    const pageSize = Number(url.searchParams.get('page_size') ?? 25);
    const today = mockToday();

    // Same 422s as the real API (api-design.md "ID Checks").
    if (!LIST_STATUSES.includes(status)) return invalid('Unknown status.');
    if (within !== null) {
      if (!Number.isInteger(within) || within < 1 || within > 365) {
        return invalid('expiring_within_days must be 1-365.');
      }
      if (status !== 'APPROVED') {
        return invalid('expiring_within_days only works with status=APPROVED.');
      }
    }
    if (q !== undefined && (q.length < 2 || q.length > 100)) {
      return invalid('Search needs 2 to 100 characters.');
    }
    if (!Number.isInteger(page) || page < 1) return invalid('page must be 1 or more.');
    if (!Number.isInteger(pageSize) || pageSize < 1 || pageSize > 100) {
      return invalid('page_size must be 1-100.');
    }

    let rows = db.users.filter((u) => u.role === 'student');
    if (status === 'PENDING') rows = rows.filter(isWaiting);
    else if (status !== 'ALL') rows = rows.filter((u) => effectiveStatus(u, today) === status);
    if (within !== null) {
      const limit = addDays(today, within);
      rows = rows.filter(
        (u) => u.verified_until !== null && u.verified_until >= today && u.verified_until <= limit,
      );
    }
    if (q) {
      rows = rows.filter(
        (u) => (u.full_name ?? '').toLowerCase().includes(q) || u.email.toLowerCase().includes(q),
      );
    }
    const byName = (a: DbUser, b: DbUser) => (a.full_name ?? '').localeCompare(b.full_name ?? '');
    rows.sort((a, b) => {
      switch (status) {
        case 'PENDING':
          return ts(a.id_card_uploaded_at!) - ts(b.id_card_uploaded_at!);
        case 'APPROVED':
        case 'EXPIRED':
          return (a.verified_until ?? '').localeCompare(b.verified_until ?? '') || byName(a, b);
        case 'REVOKED':
          return ts(b.rejected_at ?? '1970-01-01') - ts(a.rejected_at ?? '1970-01-01');
        default:
          return byName(a, b);
      }
    });

    const waiting = db.users.filter(isWaiting);
    const oldest = waiting.map((u) => u.id_card_uploaded_at!).sort((a, b) => ts(a) - ts(b))[0];
    const body: AdminStudentList = {
      ...paginate(rows.map(toAdminStudent), page, pageSize),
      waiting_count: waiting.length,
      oldest_waiting_since: oldest ? toIstIso(oldest) : null,
    };
    return HttpResponse.json(body, { headers: { 'Cache-Control': 'no-store' } });
  }),

  /** [ID approvers] One student's ID check record (deep links, refresh after an action). */
  http.get(api('/admin/users/:id'), ({ params }) => {
    const user = requireStaff('review_ids');
    if (user instanceof Response) return user;
    const student = findStudent(params.id);
    if (!student) return notAStudent();
    return HttpResponse.json(toAdminStudent(student), { headers: { 'Cache-Control': 'no-store' } });
  }),

  /** [ID approvers] Front/back ID card image (an SVG placeholder in the mock). */
  http.get(api('/admin/users/:id/id-card/:side'), ({ params }) => {
    const user = requireStaff('review_ids');
    if (user instanceof Response) return user;
    const student = findStudent(params.id);
    const side = String(params.side);
    if (!student?.id_card_uploaded_at || (side !== 'front' && side !== 'back')) {
      return apiError(404, 'NOT_FOUND', 'No ID card photo for this student.');
    }
    return new HttpResponse(idCardSvg(student, side), {
      headers: { 'Content-Type': 'image/svg+xml', 'Cache-Control': 'no-store' },
    });
  }),

  /**
   * [ID approvers] Approve several students at once (#41): 1-100 students, each once, each with
   * the required `expected_id_card_uploaded_at` (else 422). Partial success is a normal 200.
   */
  http.post(api('/admin/users/bulk-approve'), async ({ request }) => {
    const csrf = checkCsrf(request);
    if (csrf) return csrf;
    const user = requireStaff('review_ids');
    if (user instanceof Response) return user;
    const body = await readJson<Partial<BulkApproveInput>>(request);
    if (!Array.isArray(body.students) || body.students.length === 0) {
      return invalid('Pick at least one student.');
    }
    if (body.students.length > 100) return invalid('Approve at most 100 students at once.');
    // As the API's request model: every entry is an object with a string user_id.
    if (
      body.students.some(
        (s: unknown) =>
          typeof s !== 'object' ||
          s === null ||
          typeof (s as { user_id?: unknown }).user_id !== 'string',
      )
    ) {
      return invalid('Pick at least one student.');
    }
    if (new Set(body.students.map((s) => s.user_id)).size !== body.students.length) {
      return invalid('List each student only once.');
    }
    if (body.students.some((s) => !isAwareDateTime(s.expected_id_card_uploaded_at))) {
      return invalid('Send the upload time of the photos you looked at for each student.');
    }
    const override = body.verified_until ?? null;
    const outOfRange = override === null ? null : expiryOutOfRange(override);
    if (outOfRange) return outOfRange;
    // ADR-012: everyone gets approval date + verification_validity_months unless overridden.
    const until = override ?? proposedVerifiedUntil().date;
    const source = override === null ? 'validity_months' : 'manual';
    const result: BulkApproveResult = { approved: [], skipped: [], approved_count: 0 };
    // Each student is checked on their own, in request order: one never blocks the others.
    for (const { user_id: id, expected_id_card_uploaded_at: seen } of body.students) {
      const student = findStudent(id);
      if (!student) {
        result.skipped.push({ id, reason: 'NOT_FOUND' });
        continue;
      }
      // Already approved, rejected or expired: REVOKED / EXPIRED are approved one at a time.
      if (effectiveStatus(student) !== 'PENDING') {
        result.skipped.push({ id, reason: 'NOT_PENDING' });
        continue;
      }
      if (photosChanged(student, seen)) {
        result.skipped.push({ id, reason: 'PHOTOS_CHANGED' });
        continue;
      }
      if (!student.onboarding_complete) {
        result.skipped.push({ id, reason: 'INCOMPLETE' });
        continue;
      }
      approveStudent(student, until, user);
      result.approved.push({
        id: student.id,
        full_name: student.full_name,
        verified_until: until,
        source,
      });
    }
    result.approved_count = result.approved.length;
    return HttpResponse.json(result);
  }),

  /**
   * [ID approvers] APPROVED (optional verified_until), or REVOKED. REVOKED on a waiting student is
   * the reject flow of #40 (`reason_code`, `reason`; the default message when `reason` is left out);
   * REVOKED on an approved student is "stop access" (#42, `reason`), which only exists in the mock.
   * `expected_status` mismatch -> 409 INVALID_STATUS_TRANSITION.
   */
  http.patch(api('/admin/users/:id/status'), async ({ request, params }) => {
    const csrf = checkCsrf(request);
    if (csrf) return csrf;
    const user = requireStaff('review_ids');
    if (user instanceof Response) return user;
    const student = findStudent(params.id);
    if (!student) return notAStudent();
    const body = await readJson<{
      status?: string;
      verified_until?: string | null;
      reason_code?: RejectionCode | null;
      reason?: string | null;
      expected_status?: VerificationStatus | null;
      expected_id_card_uploaded_at?: string | null;
    }>(request);

    // A stale click is 409, always against the effective status (an approval past
    // verified_until reads EXPIRED).
    const current = effectiveStatus(student);
    const stale = () =>
      apiError(
        409,
        'INVALID_STATUS_TRANSITION',
        'Someone else already decided on this student. The list has been refreshed.',
      );
    if (body.expected_status && body.expected_status !== current) return stale();

    if (body.status === 'APPROVED') {
      if (current === 'APPROVED') return stale();
      if (photosChanged(student, body.expected_id_card_uploaded_at)) {
        return apiError(
          409,
          'ID_PHOTOS_CHANGED',
          'This student has sent new photos since you opened them. Please look again.',
        );
      }
      if (!student.onboarding_complete) {
        return apiError(400, 'INVALID_ONBOARDING', "This student hasn't sent ID photos yet.");
      }
      // backend resolve_verified_until (#148): a picked date must be today .. today + 10 years;
      // without one, the approval stores today + verification_validity_months.
      const picked = body.verified_until ?? null;
      const outOfRange = picked === null ? null : expiryOutOfRange(picked);
      if (outOfRange) return outOfRange;
      const until = picked ?? proposedVerifiedUntil().date;
      approveStudent(student, until, user);
      return HttpResponse.json(toAdminStudent(student));
    }

    if (body.status === 'REVOKED') {
      // #163: `reason` is cleaned (control characters out, trimmed) and must be 5-300 characters;
      // left out, the code's default message is stored, except for OTHER. Rejecting a waiting student is #163; stopping an approved one's access is #42
      // (not built: mock only).
      const code: RejectionCode = body.reason_code ?? 'OTHER';
      const cleaned = typeof body.reason === 'string' ? cleanReason(body.reason) : null;
      if (cleaned === null && code === 'OTHER') {
        return invalid('Write the message the student will see.');
      }
      if (cleaned !== null && (visibleLength(cleaned) < 5 || [...cleaned].length > 300)) {
        return invalid('Write a message of 5 to 300 characters.');
      }
      if (current === 'REVOKED') return stale();
      // Decision of 13 Dec 2026: like approve, reject needs a student who has sent everything.
      if (current === 'PENDING' && !student.onboarding_complete) {
        return apiError(
          400,
          'INVALID_ONBOARDING',
          "This student hasn't sent their details and photos yet.",
        );
      }
      const reason = cleaned ?? REJECT_REASONS.find((r) => r.code === code)!.message!;
      const wasPending = current === 'PENDING';
      const before = { verification_status: current };
      student.verification_status = 'REVOKED';
      student.rejection_reason = reason;
      student.rejection_code = code;
      student.rejected_at = toIstIso(mockNow());
      student.rejected_by_name = actorName(user);
      const now = mockNow().getTime();
      // Bookings that haven't ended (incl. one in progress) are cancelled with a reason naming the
      // revocation; the real API queues the revocation email and the cancellation emails.
      const cancelled = wasPending
        ? 0
        : cancelStudentBookings(
            student.id,
            (b) => ts(b.end_time) > now,
            OFFICE_CANCEL_REASON.accessRevoked,
          );
      logAudit({
        actor_id: user.id,
        actor_name: actorName(user),
        action_type: wasPending ? 'ID_REJECTED' : 'ACCESS_REVOKED',
        target_type: 'user',
        target_id: student.id,
        summary: wasPending
          ? `${actorName(user)} rejected ${student.full_name}'s ID photos.`
          : `${actorName(user)} revoked ${student.full_name}'s access.`,
        details: {
          reason_code: code,
          reason,
          before,
          after: { verification_status: 'REVOKED' },
          cancelled_bookings: cancelled,
        },
      });
      // The real API also queues the revocation email with the reason (business rule 7).
      return HttpResponse.json(toAdminStudent(student));
    }

    return invalid('Status must be APPROVED or REVOKED.');
  }),

  /** [ID approvers] Correct programme / year and/or set or extend verified_until. */
  http.patch(api('/admin/users/:id/verification'), async ({ request, params }) => {
    const csrf = checkCsrf(request);
    if (csrf) return csrf;
    const user = requireStaff('review_ids');
    if (user instanceof Response) return user;
    const student = findStudent(params.id);
    if (!student) return notAStudent();
    const body = await readJson<UpdateVerificationInput>(request);
    const today = mockToday();
    const before = {
      program_id: student.program_id,
      admission_year: student.admission_year,
      verified_until: student.verified_until,
      verification_status: student.verification_status,
    };

    if (body.program_id !== undefined) {
      const program = db.programs.find((p) => p.id === body.program_id && p.is_active !== false);
      if (!program) return invalid('Pick an active programme.');
    }
    if (body.admission_year !== undefined) {
      const year = Number(body.admission_year);
      const thisYear = Number(today.slice(0, 4));
      if (!Number.isInteger(year) || year < thisYear - 10 || year > thisYear + 1) {
        return invalid('Pick a real admission year.');
      }
    }
    if (body.verified_until !== undefined) {
      if (body.verified_until === null || !DATE_RE.test(body.verified_until)) {
        return invalid('Pick the date until which this student can book.');
      }
    }

    if (body.program_id !== undefined) student.program_id = body.program_id;
    if (body.admission_year !== undefined) student.admission_year = Number(body.admission_year);

    // ADR-012: correcting the programme or year no longer changes verified_until.
    const until = body.verified_until ?? undefined;
    if (until !== undefined) {
      const newUntil = until;
      student.verified_until = newUntil;
      if (student.verification_status === 'EXPIRED' && newUntil >= today) {
        student.verification_status = 'APPROVED';
      } else if (student.verification_status === 'APPROVED' && newUntil < today) {
        student.verification_status = 'EXPIRED';
      }
      // Shortening verified_until cancels bookings dated after it (booking-engine.md §5).
      cancelStudentBookings(
        student.id,
        (b) => b.booking_date > newUntil,
        OFFICE_CANCEL_REASON.verificationExpired,
      );
    }

    logAudit({
      actor_id: user.id,
      actor_name: actorName(user),
      action_type: 'VERIFICATION_UPDATED',
      target_type: 'user',
      target_id: student.id,
      summary: `${actorName(user)} updated ${student.full_name}'s ID check details.`,
      details: {
        before,
        after: {
          program_id: student.program_id,
          admission_year: student.admission_year,
          verified_until: student.verified_until,
          verification_status: student.verification_status,
        },
      },
    });
    return HttpResponse.json(toAdminStudent(student));
  }),

  /** [SA] Delete a student's ID photos on request: they must send new photos before booking. */
  http.delete(api('/admin/users/:id/id-card'), ({ request, params }) => {
    const csrf = checkCsrf(request);
    if (csrf) return csrf;
    const user = requireStaff('delete_id_photos');
    if (user instanceof Response) return user;
    const student = findStudent(params.id);
    if (!student?.id_card_uploaded_at) return apiError(404, 'NOT_FOUND', 'No ID photos stored.');
    const status = effectiveStatus(student);
    const before = {
      verification_status: status,
      verified_until: student.verified_until,
    };
    // Both cases: the photos, the upload time and the consent go; without photos the student is
    // back on /onboarding (never in the waiting queue).
    student.id_card_uploaded_at = null;
    student.id_card_consent_at = null;
    student.onboarding_complete = false;
    delete student.id_card_photos;
    student.is_resubmission = false;
    let cancelled = 0;
    if (status === 'APPROVED' || status === 'PENDING') {
      // api-design.md: reset to PENDING and clear the end date; an APPROVED student loses access
      // at once, so their bookings that haven't ended are cancelled (and emailed, in the real API).
      student.verification_status = 'PENDING';
      student.verified_until = null;
      const now = mockNow().getTime();
      cancelled = cancelStudentBookings(
        student.id,
        (b) => ts(b.end_time) > now,
        OFFICE_CANCEL_REASON.idPhotosDeleted,
      );
    } else {
      // REVOKED / EXPIRED: keep the status and verified_until; they already cannot book.
      student.verification_status = status;
    }
    logAudit({
      actor_id: user.id,
      actor_name: actorName(user),
      action_type: 'ID_PHOTOS_DELETED',
      target_type: 'user',
      target_id: student.id,
      summary: `${actorName(user)} deleted ${student.full_name}'s ID photos on request.`,
      details: {
        before,
        after: {
          verification_status: student.verification_status,
          verified_until: student.verified_until,
        },
        cancelled_bookings: cancelled,
      },
    });
    return new HttpResponse(null, { status: 204 });
  }),

  /* ── History & export (owner: history page · AD09) ──────────────────────────────────────
   * TODO GET /admin/bookings/history?...&format=json|csv|xlsx                      (view_history)
   *        json → HistoryPage via paginate(); csv → text/csv + Content-Disposition: attachment.
   * TODO GET /admin/analytics?from_date=&to_date=                                (view_dashboard)
   */
];
