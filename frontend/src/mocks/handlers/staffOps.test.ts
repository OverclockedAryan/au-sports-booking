import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import { isApiError } from '@/lib/api/client';
import {
  bulkApproveUsers,
  cancelPlayerBooking,
  deleteIdCardPhotos,
  getSlotRoster,
  getTodayBoard,
  listUsers,
  markNoShow,
  undoNoShow,
  updateUserStatus,
  updateUserVerification,
} from '@/lib/api/endpoints';
import type { BulkApproveInput } from '@/lib/api/types';
import { VERIFICATION_EXPIRED } from '@/lib/cancellationReason';
import { addDays, istDateTime } from '@/lib/time';
import { mockToday } from '../clock';
import { db, newId, resetDb } from '../db';
import { addMonths, OFFICE_CANCEL_REASON, runExpirySweep } from '../rules';
import { server } from '../node';
import { setPersonaId, type PersonaId } from '../personas';
import { ensureMockCsrfCookie } from '../utils';

/*
 * Today / roster / override and ID-check endpoints, incl. the role matrix (403 FORBIDDEN_ROLE).
 * Mock clock: 2:20 PM IST, so the 2 PM slot started 20 minutes ago (no-show allowed after 10).
 */
beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
afterEach(() => server.resetHandlers());
afterAll(() => server.close());
beforeEach(() => {
  resetDb();
  ensureMockCsrfCookie();
});

const as = (persona: PersonaId) => setPersonaId(persona);
const at = (hhmm: string) => istDateTime(mockToday(), hhmm);

async function errorOf(promise: Promise<unknown>) {
  try {
    await promise;
  } catch (error) {
    if (isApiError(error)) return { status: error.status, code: error.code };
    throw error;
  }
  throw new Error('expected the request to fail');
}

function court1Players(hhmm: string) {
  const start = Date.parse(at(hhmm));
  return db.bookings.filter(
    (b) => b.venue_id === 1 && Date.parse(b.start_time) === start && b.status === 'CONFIRMED',
  );
}

describe('Today board and roster', () => {
  it('lists every active court with slots, players and no_show_allowed_from (all staff)', async () => {
    as('view_only');
    const board = await getTodayBoard();
    expect(board.venues.map((v) => `${v.sport_name} ${v.name}`)).toContain('Badminton Court 1');
    expect(board.venues.some((v) => v.name === 'Court 5')).toBe(false); // closed, no bookings
    const court1 = board.venues.find((v) => v.venue_id === 1)!;
    const twoPm = court1.slots.find((s) => Date.parse(s.start) === Date.parse(at('14:00')))!;
    expect(twoPm).toMatchObject({ capacity: 4, booked_count: 3, spots_left: 1 });
    expect(twoPm.players).toHaveLength(3);
    expect(Date.parse(twoPm.no_show_allowed_from)).toBe(Date.parse(at('14:10')));
    const sixPm = court1.slots.find((s) => Date.parse(s.start) === Date.parse(at('18:00')))!;
    expect(sixPm.block_reason).toBe('Practice');
  });

  it('returns one roster, and 404 for an unknown court', async () => {
    as('reception_admin');
    const roster = await getSlotRoster({ venue_id: 1, start: at('14:00') });
    expect(roster).toMatchObject({ name: 'Court 1', sport_name: 'Badminton', booked_count: 3 });
    await expect(errorOf(getSlotRoster({ venue_id: 999, start: at('14:00') }))).resolves.toEqual({
      status: 404,
      code: 'NOT_FOUND',
    });
  });
});

describe('POST /admin/bookings/{id}/override', () => {
  it('marks a no-show only after start + no_show_after_mins', async () => {
    as('reception_admin');
    const [player] = court1Players('14:00');
    const updated = await markNoShow(player.id);
    expect(updated.status).toBe('NO_SHOW');
    expect(court1Players('14:00')).toHaveLength(2); // the spot is free again

    const [later] = court1Players('15:00');
    await expect(errorOf(markNoShow(later.id))).resolves.toEqual({
      status: 400,
      code: 'NO_SHOW_TOO_EARLY',
    });
  });

  it('undoes a no-show, but refuses with 409 SLOT_FULL once the freed spot is re-booked', async () => {
    as('super_admin');
    const [player] = court1Players('14:00');
    await markNoShow(player.id);
    expect((await undoNoShow(player.id)).status).toBe('CONFIRMED');

    await markNoShow(player.id);
    // Two walk-ins take the free spots (the slot was 3/4, the no-show freed a second spot).
    for (const userId of ['u-p100', 'u-p101']) {
      const taken = new Set(court1Players('14:00').map((b) => b.spot_no));
      db.bookings.push({
        ...player,
        id: newId('b'),
        user_id: userId,
        status: 'CONFIRMED',
        spot_no: [1, 2, 3, 4].find((n) => !taken.has(n))!,
        no_show_at: null,
        no_show_by_name: null,
      });
    }
    expect(court1Players('14:00')).toHaveLength(4);
    await expect(errorOf(undoNoShow(player.id))).resolves.toEqual({
      status: 409,
      code: 'SLOT_FULL',
    });
  });

  it('cancels one player only with a reason', async () => {
    as('reception_admin');
    const [player] = court1Players('16:00');
    await expect(errorOf(cancelPlayerBooking(player.id, '  '))).resolves.toEqual({
      status: 400,
      code: 'INVALID_OVERRIDE',
    });
    const cancelled = await cancelPlayerBooking(player.id, 'Court needs repair');
    expect(cancelled).toMatchObject({
      status: 'CANCELLED_BY_ADMIN',
      cancellation_reason: 'Court needs repair',
    });
    expect(db.audit[0].action_type).toBe('BOOKING_CANCELLED_BY_STAFF');
  });

  it('accepts an optional no-show note, and refuses the loser of a race with INVALID_OVERRIDE', async () => {
    as('reception_admin');
    const [first, second] = court1Players('14:00');
    await markNoShow(first.id, 'Did not turn up');
    expect(db.audit[0].details.reason).toBe('Did not turn up');
    // The student self-cancelled a moment earlier: the staff action loses.
    db.bookings.find((b) => b.id === second.id)!.status = 'CANCELLED_BY_USER';
    await expect(errorOf(cancelPlayerBooking(second.id, 'Court repair'))).resolves.toEqual({
      status: 400,
      code: 'INVALID_OVERRIDE',
    });
    await expect(errorOf(markNoShow(second.id))).resolves.toEqual({
      status: 400,
      code: 'INVALID_OVERRIDE',
    });
  });

  it('is refused for View only (403 FORBIDDEN_ROLE)', async () => {
    as('view_only');
    const [player] = court1Players('14:00');
    await expect(errorOf(markNoShow(player.id))).resolves.toEqual({
      status: 403,
      code: 'FORBIDDEN_ROLE',
    });
  });
});

describe('ID checks', () => {
  it('lists the waiting queue oldest first, for ID approvers only', async () => {
    as('reception_admin');
    const waiting = await listUsers({ status: 'PENDING' });
    expect(waiting).toMatchObject({ total: 7, page: 1, page_size: 25, waiting_count: 7 });
    expect(waiting.oldest_waiting_since).toBe(waiting.items[0].id_card_uploaded_at);
    expect(waiting.items.map((s) => s.full_name)).toEqual([
      'Riya Shah',
      'Meera Vora',
      'Diya Joshi',
      'Ishaan Rao',
      'Kabir Mehta',
      'Neha Sharma',
      'Aarav Patel',
    ]);
    expect(waiting.items[0]).toMatchObject({
      // ADR-012: approving today stores today + verification_validity_months (6)
      proposed_verified_until: addMonths(mockToday(), 6),
      proposed_verified_until_source: 'validity_months',
      has_front_photo: true,
      has_back_photo: true,
      front_photo_url: '/api/v1/admin/users/u-riya/id-card/front',
      rejection: null,
    });
    const expiring = await listUsers({ status: 'APPROVED', expiring_within_days: 30 });
    expect(expiring.items.map((s) => s.full_name)).toEqual(['Farhan Qureshi', 'Lavanya Pillai']);
    // The header always describes the waiting queue, whatever the filter.
    expect(expiring).toMatchObject({ total: 2, waiting_count: 7 });

    as('view_only');
    await expect(errorOf(listUsers({ status: 'PENDING' }))).resolves.toEqual({
      status: 403,
      code: 'FORBIDDEN_ROLE',
    });
    as('super_admin');
    db.settings.id_approver_roles = ['super_admin'];
    as('reception_admin');
    await expect(errorOf(listUsers({ status: 'PENDING' }))).resolves.toEqual({
      status: 403,
      code: 'FORBIDDEN_ROLE',
    });
  });

  it('approves for verification_validity_months by default, or until the date the approver picked', async () => {
    as('reception_admin');
    // ADR-012: no date needed — approval date + 6 months.
    const approved = await updateUserStatus('u-aarav', { status: 'APPROVED' });
    expect(approved).toMatchObject({
      verification_status: 'APPROVED',
      verified_until: addMonths(mockToday(), 6),
    });

    const until = addDays(mockToday(), 200);
    const picked = await updateUserStatus('u-neha', { status: 'APPROVED', verified_until: until });
    expect(picked).toMatchObject({ verification_status: 'APPROVED', verified_until: until });

    // The Super admin can change the period on Booking rules; the next proposal follows it.
    db.settings.verification_validity_months = 12;
    const [riya] = (await listUsers({ status: 'PENDING', q: 'riya' })).items;
    expect(riya.proposed_verified_until).toBe(addMonths(mockToday(), 12));
  });

  it('a stale approve (someone already decided) is 409 INVALID_STATUS_TRANSITION', async () => {
    as('reception_admin');
    const until = addDays(mockToday(), 200);
    await updateUserStatus('u-aarav', { status: 'APPROVED', verified_until: until });
    await expect(
      errorOf(
        updateUserStatus('u-aarav', {
          status: 'APPROVED',
          verified_until: until,
          expected_status: 'PENDING',
        }),
      ),
    ).resolves.toEqual({ status: 409, code: 'INVALID_STATUS_TRANSITION' });
  });

  it('pages the list and refuses what the API refuses (422)', async () => {
    as('reception_admin');
    const first = await listUsers({ status: 'APPROVED', page: 1, page_size: 10 });
    const second = await listUsers({ status: 'APPROVED', page: 2, page_size: 10 });
    expect(first.items).toHaveLength(10);
    expect(first.total).toBeGreaterThan(20);
    expect(second).toMatchObject({ page: 2, page_size: 10, total: first.total });
    expect(second.items[0].id).not.toBe(first.items[0].id);

    for (const params of [
      { status: 'PENDING' as const, q: 'a' },
      { status: 'PENDING' as const, expiring_within_days: 30 },
      { status: 'APPROVED' as const, page_size: 101 },
    ]) {
      await expect(errorOf(listUsers(params))).resolves.toEqual({
        status: 422,
        code: 'VALIDATION_ERROR',
      });
    }
  });

  it('lists an approval past its end date as EXPIRED (effective status)', async () => {
    as('reception_admin');
    db.users.find((u) => u.id === 'u-expiring-1')!.verified_until = addDays(mockToday(), -1);
    const expired = await listUsers({ status: 'EXPIRED' });
    expect(expired.items.map((s) => s.id)).toContain('u-expiring-1');
    const approved = await listUsers({ status: 'APPROVED', q: 'farhan' });
    expect(approved.total).toBe(0);
  });

  // backend resolve_verified_until: a picked date must be today .. today + 10 years, else
  // 400 VERIFICATION_EXPIRY_REQUIRED (the page then shows the date field), never a 422.
  it('refuses an approval date before today or over 10 years ahead with VERIFICATION_EXPIRY_REQUIRED', async () => {
    as('reception_admin');
    for (const verified_until of [addDays(mockToday(), -1), addDays(mockToday(), 3700)]) {
      await expect(
        errorOf(updateUserStatus('u-aarav', { status: 'APPROVED', verified_until })),
      ).resolves.toEqual({ status: 400, code: 'VERIFICATION_EXPIRY_REQUIRED' });
    }
    // The edges are allowed: today, and exactly ten years from today.
    const today = mockToday();
    await expect(
      updateUserStatus('u-aarav', { status: 'APPROVED', verified_until: today }),
    ).resolves.toMatchObject({ verification_status: 'APPROVED', verified_until: today });
    const tenYears = `${Number(today.slice(0, 4)) + 10}${today.slice(4)}`;
    await expect(
      updateUserStatus('u-neha', { status: 'APPROVED', verified_until: tenYears }),
    ).resolves.toMatchObject({ verified_until: tenYears });
  });

  it('rejects with a reason code and the reason the student reads', async () => {
    as('reception_admin');
    const rejected = await updateUserStatus('u-kabir', {
      status: 'REVOKED',
      reason_code: 'PHOTO_UNCLEAR',
      reason: 'Your photo is blurry or too dark.',
      expected_status: 'PENDING',
    });
    expect(rejected).toMatchObject({
      verification_status: 'REVOKED',
      rejection: { reason_code: 'PHOTO_UNCLEAR', message: 'Your photo is blurry or too dark.' },
    });
    expect(rejected.rejection?.rejected_by?.full_name).toBeTruthy();
    expect(db.audit[0].action_type).toBe('ID_REJECTED');
  });

  it("stores the code's default message when no reason is sent, but OTHER needs one", async () => {
    as('reception_admin');
    await expect(
      errorOf(updateUserStatus('u-kabir', { status: 'REVOKED', reason_code: 'OTHER' })),
    ).resolves.toEqual({ status: 422, code: 'VALIDATION_ERROR' });
    const rejected = await updateUserStatus('u-kabir', {
      status: 'REVOKED',
      reason_code: 'NOT_AU_ID',
    });
    expect(rejected.rejection?.message).toMatch(/^This doesn't look like an Ahmedabad University/);
  });

  it('cleans a reject reason like the API: control characters out, then 5-300 characters', async () => {
    as('reception_admin');
    // Only control characters and spaces: nothing left after cleaning.
    await expect(
      errorOf(
        updateUserStatus('u-kabir', {
          status: 'REVOKED',
          reason_code: 'OTHER',
          reason: '\u0001\u0002 \u0003\u0004\u0005\u0006',
        }),
      ),
    ).resolves.toEqual({ status: 422, code: 'VALIDATION_ERROR' });
    await expect(
      errorOf(updateUserStatus('u-kabir', { status: 'REVOKED', reason: 'x'.repeat(301) })),
    ).resolves.toEqual({ status: 422, code: 'VALIDATION_ERROR' });
    expect(db.users.find((u) => u.id === 'u-kabir')!.verification_status).toBe('PENDING');

    const rejected = await updateUserStatus('u-kabir', {
      status: 'REVOKED',
      reason: '  Send\u0000 both sides.\u0007  ',
    });
    expect(rejected.rejection).toMatchObject({ reason_code: 'OTHER', message: 'Send both sides.' });
    // Rejecting again is a stale click.
    await expect(
      errorOf(updateUserStatus('u-kabir', { status: 'REVOKED', reason_code: 'NOT_AU_ID' })),
    ).resolves.toEqual({ status: 409, code: 'INVALID_STATUS_TRANSITION' });
  });

  it('does not count invisible characters and drops direction controls, like the API', async () => {
    as('reception_admin');
    await expect(
      errorOf(
        updateUserStatus('u-kabir', { status: 'REVOKED', reason: '\u200b\u200c\u200d\u2060\u202e' }),
      ),
    ).resolves.toEqual({ status: 422, code: 'VALIDATION_ERROR' });
    const rejected = await updateUserStatus('u-kabir', {
      status: 'REVOKED',
      reason: 'Please \u202eretake\u202c it.',
    });
    expect(rejected.rejection?.message).toBe('Please retake it.');
  });

  it('refuses to reject a student who has not sent their details and photos', async () => {
    as('reception_admin');
    await expect(
      errorOf(
        updateUserStatus('u-student-new', { status: 'REVOKED', reason_code: 'PHOTO_UNCLEAR' }),
      ),
    ).resolves.toEqual({ status: 400, code: 'INVALID_ONBOARDING' });
    expect(db.users.find((u) => u.id === 'u-student-new')!.verification_status).toBe('PENDING');
  });

  it('refuses nonsense paging with 422 and answers a page past the end with no items', async () => {
    as('reception_admin');
    for (const params of [
      { page: 0 },
      { page: -1 },
      { page: 1.5 },
      { page_size: 0 },
      { page: Number.NaN },
    ]) {
      await expect(errorOf(listUsers({ status: 'APPROVED', ...params }))).resolves.toEqual({
        status: 422,
        code: 'VALIDATION_ERROR',
      });
    }
    const far = await listUsers({ status: 'APPROVED', page: 1_000_000 });
    expect(far.items).toEqual([]);
    expect(far.total).toBeGreaterThan(0);
    expect(far).toMatchObject({ page: 1_000_000, waiting_count: 7 });
  });

  it('answers 409 INVALID_STATUS_TRANSITION when expected_status is stale', async () => {
    as('reception_admin');
    await updateUserStatus('u-kabir', {
      status: 'APPROVED',
      verified_until: addDays(mockToday(), 100),
    });
    await expect(
      errorOf(
        updateUserStatus('u-kabir', {
          status: 'REVOKED',
          reason_code: 'PHOTO_UNCLEAR',
          expected_status: 'PENDING',
        }),
      ),
    ).resolves.toEqual({ status: 409, code: 'INVALID_STATUS_TRANSITION' });
  });

  it('pages the list and refuses a one-character search', async () => {
    as('reception_admin');
    const second = await listUsers({ status: 'PENDING', page: 2, page_size: 3 });
    expect(second).toMatchObject({ total: 7, page: 2, page_size: 3 });
    expect(second.items).toHaveLength(3);
    await expect(errorOf(listUsers({ status: 'PENDING', q: 'a' }))).resolves.toEqual({
      status: 422,
      code: 'VALIDATION_ERROR',
    });
  });

  it('revoking access cancels bookings that have not ended, with a reason naming the revocation', async () => {
    as('reception_admin');
    await updateUserStatus('u-student-approved', {
      status: 'REVOKED',
      reason_code: 'OTHER',
      reason: 'Not a student',
    });
    const today = db.bookings.find(
      (b) => b.user_id === 'u-student-approved' && b.booking_date === mockToday(),
    )!;
    expect(today).toMatchObject({
      status: 'CANCELLED_BY_ADMIN',
      cancellation_reason: OFFICE_CANCEL_REASON.accessRevoked,
    });
  });

  it('shortening verified_until cancels later bookings as VERIFICATION_EXPIRED', async () => {
    as('reception_admin');
    const yesterday = addDays(mockToday(), -1);
    await updateUserVerification('u-student-approved', { verified_until: yesterday });
    const today = db.bookings.find(
      (b) => b.user_id === 'u-student-approved' && b.booking_date === mockToday(),
    )!;
    expect(today).toMatchObject({
      status: 'CANCELLED_BY_ADMIN',
      cancellation_reason: VERIFICATION_EXPIRED,
    });
  });

  it('the expiry sweep expires students and cancels later bookings as VERIFICATION_EXPIRED', () => {
    const ananya = db.users.find((u) => u.id === 'u-student-approved')!;
    ananya.verified_until = addDays(mockToday(), -1);
    expect(runExpirySweep()).toBe(1);
    expect(ananya.verification_status).toBe('EXPIRED');
    expect(
      db.bookings.find((b) => b.user_id === ananya.id && b.booking_date === mockToday()),
    ).toMatchObject({ status: 'CANCELLED_BY_ADMIN', cancellation_reason: VERIFICATION_EXPIRED });
    expect(runExpirySweep()).toBe(0);
  });

  /** Each id with the upload time of the photos on file now (what an approver just looked at). */
  const seenNow = (...ids: string[]) =>
    ids.map((id) => ({
      user_id: id,
      expected_id_card_uploaded_at:
        db.users.find((u) => u.id === id)?.id_card_uploaded_at ?? '2026-01-01T09:00:00+05:30',
    }));

  it('bulk-approves everyone for 6 months (or one picked date), skipping decided students', async () => {
    as('super_admin');
    const sixMonths = await bulkApproveUsers({
      students: seenNow('u-riya', 'u-meera'),
      verified_until: null,
    });
    // #41: each approved student comes back with the date they got and where it came from.
    expect(sixMonths).toEqual({
      approved: [
        {
          id: 'u-riya',
          full_name: 'Riya Shah',
          verified_until: addMonths(mockToday(), 6),
          source: 'validity_months',
        },
        {
          id: 'u-meera',
          full_name: 'Meera Vora',
          verified_until: addMonths(mockToday(), 6),
          source: 'validity_months',
        },
      ],
      skipped: [],
      approved_count: 2,
    });
    expect(db.users.find((u) => u.id === 'u-meera')?.verified_until).toBe(
      addMonths(mockToday(), 6),
    );

    const until = addDays(mockToday(), 100);
    const picked = await bulkApproveUsers({
      students: seenNow('u-riya', 'u-diya'),
      verified_until: until,
    });
    // Riya is already approved, so only Diya is; the picked date is "manual".
    expect(picked).toEqual({
      approved: [
        { id: 'u-diya', full_name: 'Diya Joshi', verified_until: until, source: 'manual' },
      ],
      skipped: [{ id: 'u-riya', reason: 'NOT_PENDING' }],
      approved_count: 1,
    });
    expect(db.users.find((u) => u.id === 'u-diya')?.verified_until).toBe(until);

    await expect(
      errorOf(
        bulkApproveUsers({ students: seenNow('u-neha'), verified_until: addDays(mockToday(), -1) }),
      ),
    ).resolves.toEqual({ status: 400, code: 'VERIFICATION_EXPIRY_REQUIRED' });
  });

  it('bulk approve skips rejected, expired, staff and unknown ids, in request order', async () => {
    as('reception_admin');
    const result = await bulkApproveUsers({
      students: seenNow('u-student-rejected', 'u-neha', 'u-student-expired', 'u-sonia', 'u-nobody'),
      verified_until: null,
    });
    expect(result.approved.map((a) => a.id)).toEqual(['u-neha']);
    expect(result.approved_count).toBe(1);
    expect(result.skipped).toEqual([
      { id: 'u-student-rejected', reason: 'NOT_PENDING' },
      { id: 'u-student-expired', reason: 'NOT_PENDING' },
      { id: 'u-sonia', reason: 'NOT_FOUND' },
      { id: 'u-nobody', reason: 'NOT_FOUND' },
    ]);
    expect(db.users.find((u) => u.id === 'u-student-rejected')!.verification_status).toBe(
      'REVOKED',
    );
  });

  it('bulk approve needs the seen photo time for every student, each listed once (422)', async () => {
    as('reception_admin');
    for (const students of [
      [{ user_id: 'u-neha' }],
      [{ user_id: 'u-neha', expected_id_card_uploaded_at: null }],
      [...seenNow('u-neha'), ...seenNow('u-neha')],
    ]) {
      await expect(
        errorOf(
          bulkApproveUsers({
            students: students as BulkApproveInput['students'],
            verified_until: null,
          }),
        ),
      ).resolves.toEqual({ status: 422, code: 'VALIDATION_ERROR' });
    }
    expect(db.users.find((u) => u.id === 'u-neha')!.verification_status).toBe('PENDING');
  });

  it('bulk approve refuses an upload time without a UTC offset (422), as the API does', async () => {
    as('reception_admin');
    const seen = db.users.find((u) => u.id === 'u-neha')!.id_card_uploaded_at!;
    for (const time of [seen.replace(/(Z|[+-]\d{2}:\d{2})$/, ''), '2026-12-12 10:00:00']) {
      await expect(
        errorOf(
          bulkApproveUsers({
            students: [{ user_id: 'u-neha', expected_id_card_uploaded_at: time }],
            verified_until: null,
          }),
        ),
      ).resolves.toEqual({ status: 422, code: 'VALIDATION_ERROR' });
    }
    expect(db.users.find((u) => u.id === 'u-neha')!.verification_status).toBe('PENDING');
    // The same instant written in UTC is still the photos that were seen.
    const inUtc = new Date(seen).toISOString();
    const result = await bulkApproveUsers({
      students: [{ user_id: 'u-neha', expected_id_card_uploaded_at: inUtc }],
      verified_until: null,
    });
    expect(result.approved_count).toBe(1);
  });

  it('bulk approve skips only the student whose photos changed since they were seen', async () => {
    as('reception_admin');
    const batch = seenNow('u-riya', 'u-meera');
    db.users.find((u) => u.id === 'u-meera')!.id_card_uploaded_at = new Date().toISOString();

    const result = await bulkApproveUsers({
      students: batch,
      verified_until: addDays(mockToday(), 100),
    });

    expect(result.approved.map((a) => a.id)).toEqual(['u-riya']);
    expect(result.skipped).toEqual([{ id: 'u-meera', reason: 'PHOTOS_CHANGED' }]);
    expect(db.users.find((u) => u.id === 'u-meera')!.verification_status).toBe('PENDING');
  });

  it('extends an expired student back to APPROVED', async () => {
    as('reception_admin');
    const until = addDays(mockToday(), 60);
    const extended = await updateUserVerification('u-student-expired', { verified_until: until });
    expect(extended).toMatchObject({ verification_status: 'APPROVED', verified_until: until });
  });

  it('lets only Super admins delete ID photos', async () => {
    as('reception_admin');
    await expect(errorOf(deleteIdCardPhotos('u-student-approved'))).resolves.toEqual({
      status: 403,
      code: 'FORBIDDEN_ROLE',
    });
    as('super_admin');
    await deleteIdCardPhotos('u-student-approved');
    const ananya = db.users.find((u) => u.id === 'u-student-approved')!;
    expect(ananya).toMatchObject({
      verification_status: 'PENDING',
      onboarding_complete: false,
      id_card_uploaded_at: null,
    });
    expect(ananya.verified_until).toBeNull();
    expect(ananya.id_card_consent_at).toBeNull();
    // Her 5 PM booking today was cancelled, with a reason naming the ID-photo deletion.
    expect(
      db.bookings.find((b) => b.user_id === ananya.id && b.booking_date === mockToday()),
    ).toMatchObject({
      status: 'CANCELLED_BY_ADMIN',
      cancellation_reason: OFFICE_CANCEL_REASON.idPhotosDeleted,
    });
  });

  it('keeps a REVOKED or EXPIRED student in their status and only removes the photos', async () => {
    as('super_admin');
    await deleteIdCardPhotos('u-student-expired');
    await deleteIdCardPhotos('u-student-rejected');
    const vikram = db.users.find((u) => u.id === 'u-student-expired')!;
    const rohan = db.users.find((u) => u.id === 'u-student-rejected')!;
    expect(vikram).toMatchObject({
      verification_status: 'EXPIRED',
      verified_until: addDays(mockToday(), -1),
      id_card_uploaded_at: null,
      id_card_consent_at: null,
      onboarding_complete: false,
    });
    expect(rohan).toMatchObject({ verification_status: 'REVOKED', id_card_uploaded_at: null });
    // No photos left: a second delete is 404.
    await expect(errorOf(deleteIdCardPhotos('u-student-rejected'))).resolves.toEqual({
      status: 404,
      code: 'NOT_FOUND',
    });
  });
});

describe('ID checks — one-off end dates (#148: today to 10 years ahead)', () => {
  const seen = (id: string) => ({
    user_id: id,
    // #41: always a photo time; an unknown id gets any well-formed one.
    expected_id_card_uploaded_at:
      db.users.find((u) => u.id === id)?.id_card_uploaded_at ?? '2026-01-01T09:00:00+05:30',
  });
  const approve = (id: string, verified_until: unknown) =>
    updateUserStatus(id, {
      status: 'APPROVED',
      verified_until: verified_until as string,
      expected_status: 'PENDING',
    });
  const bulk = (ids: string[], verified_until: unknown) =>
    bulkApproveUsers({ students: ids.map(seen), verified_until: verified_until as string });
  const tenYears = () => `${Number(mockToday().slice(0, 4)) + 10}${mockToday().slice(4)}`;

  it('accepts today and exactly 10 years ahead, one by one and in bulk', async () => {
    as('reception_admin');
    await approve('u-riya', mockToday());
    expect(db.users.find((u) => u.id === 'u-riya')!.verified_until).toBe(mockToday());
    const result = await bulk(['u-meera'], tenYears());
    expect(result).toEqual({
      approved: [
        { id: 'u-meera', full_name: 'Meera Vora', verified_until: tenYears(), source: 'manual' },
      ],
      skipped: [],
      approved_count: 1,
    });
    expect(db.users.find((u) => u.id === 'u-meera')!.verified_until).toBe(tenYears());
  });

  it.each([
    ['yesterday', () => addDays(mockToday(), -1)],
    ['10 years and a day ahead', () => addDays(tenYears(), 1)],
  ])('refuses %s with 400 VERIFICATION_EXPIRY_REQUIRED and changes nothing', async (_l, date) => {
    as('reception_admin');
    await expect(errorOf(approve('u-riya', date()))).resolves.toEqual({
      status: 400,
      code: 'VERIFICATION_EXPIRY_REQUIRED',
    });
    await expect(errorOf(bulk(['u-meera'], date()))).resolves.toEqual({
      status: 400,
      code: 'VERIFICATION_EXPIRY_REQUIRED',
    });
    expect(db.users.find((u) => u.id === 'u-riya')!.verification_status).toBe('PENDING');
    expect(db.users.find((u) => u.id === 'u-meera')!.verification_status).toBe('PENDING');
  });

  it.each([
    ['an impossible day', '2027-02-30'],
    ['an impossible month', '2027-13-01'],
    ['a short form', '2027-6-1'],
    ['a date-time', '2027-06-11T00:00:00+05:30'],
    ['words', 'next year'],
    ['a number', 20270611],
    ['an object', { date: '2027-06-11' }],
  ])(
    'refuses %s as a malformed date (422, as the API does) and changes nothing',
    async (_l, date) => {
      as('reception_admin');
      await expect(errorOf(approve('u-riya', date))).resolves.toEqual({
        status: 422,
        code: 'VALIDATION_ERROR',
      });
      await expect(errorOf(bulk(['u-meera'], date))).resolves.toEqual({
        status: 422,
        code: 'VALIDATION_ERROR',
      });
      expect(db.users.find((u) => u.id === 'u-riya')!.verification_status).toBe('PENDING');
      expect(db.users.find((u) => u.id === 'u-meera')!.verification_status).toBe('PENDING');
    },
  );

  it('without a date, everyone gets today + verification_validity_months (31 Aug clamp)', async () => {
    as('reception_admin');
    db.settings.verification_validity_months = 1;
    await approve('u-riya', null);
    expect(db.users.find((u) => u.id === 'u-riya')!.verified_until).toBe(addMonths(mockToday(), 1));
    db.settings.verification_validity_months = 60;
    await bulk(['u-meera'], null);
    expect(db.users.find((u) => u.id === 'u-meera')!.verified_until).toBe(
      addMonths(mockToday(), 60),
    );
  });

  it('bulk approve: an empty or missing student list is a 422, and decided students are skipped', async () => {
    as('reception_admin');
    await expect(
      errorOf(bulkApproveUsers({ students: [], verified_until: null })),
    ).resolves.toEqual({ status: 422, code: 'VALIDATION_ERROR' });
    await expect(errorOf(bulkApproveUsers({ verified_until: null } as never))).resolves.toEqual({
      status: 422,
      code: 'VALIDATION_ERROR',
    });
    const result = await bulk(['u-riya', 'u-nobody'], null);
    expect(result.approved.map((a) => a.id)).toEqual(['u-riya']);
    expect(result.approved_count).toBe(1);
    expect(result.skipped).toEqual([{ id: 'u-nobody', reason: 'NOT_FOUND' }]);
    expect(result).not.toHaveProperty('needs_verified_until');
  });
});

describe('ID checks — bulk approve request checks (#41)', () => {
  const photoTime = (id: string) => db.users.find((u) => u.id === id)!.id_card_uploaded_at!;
  const send = (students: unknown[]) =>
    bulkApproveUsers({ students: students as BulkApproveInput['students'], verified_until: null });

  it('every requested id lands in exactly one of approved / skipped, in request order', async () => {
    as('reception_admin');
    db.users.find((u) => u.id === 'u-meera')!.id_card_uploaded_at = new Date().toISOString();
    const ids = ['u-diya', 'u-meera', 'u-nobody', 'u-riya', 'u-student-rejected'];
    const result = await send(
      ids.map((id) => ({
        user_id: id,
        expected_id_card_uploaded_at:
          id === 'u-meera'
            ? '2026-01-01T09:00:00+05:30'
            : (db.users.find((u) => u.id === id)?.id_card_uploaded_at ?? '2026-01-01T09:00:00Z'),
      })),
    );
    expect(result.approved.map((a) => a.id)).toEqual(['u-diya', 'u-riya']);
    expect(result.skipped).toEqual([
      { id: 'u-meera', reason: 'PHOTOS_CHANGED' },
      { id: 'u-nobody', reason: 'NOT_FOUND' },
      { id: 'u-student-rejected', reason: 'NOT_PENDING' },
    ]);
    expect(result.approved_count).toBe(result.approved.length);
    expect(
      [...result.approved.map((a) => a.id), ...result.skipped.map((s) => s.id)].sort(),
    ).toEqual([...ids].sort());
  });

  it('the same instant written with another offset is not "new photos"', async () => {
    as('reception_admin');
    const utc = new Date(Date.parse(photoTime('u-riya'))).toISOString();
    const result = await send([{ user_id: 'u-riya', expected_id_card_uploaded_at: utc }]);
    expect(result.approved.map((a) => a.id)).toEqual(['u-riya']);
  });

  it('refuses more than 100 students with 422 and takes exactly 100', async () => {
    as('reception_admin');
    const many = (n: number) =>
      Array.from({ length: n }, (_, i) => ({
        user_id: `u-ghost-${i}`,
        expected_id_card_uploaded_at: '2026-01-01T09:00:00+05:30',
      }));
    await expect(errorOf(send(many(101)))).resolves.toEqual({
      status: 422,
      code: 'VALIDATION_ERROR',
    });
    const result = await send(many(100));
    expect(result.approved_count).toBe(0);
    expect(result.skipped).toHaveLength(100);
  });

  it.each([
    ['garbage', 'yesterday-ish'],
    ['a number', 1765440000000],
    ['an empty string', ''],
  ])('refuses a photo time that is %s with 422', async (_l, time) => {
    as('reception_admin');
    await expect(
      errorOf(send([{ user_id: 'u-riya', expected_id_card_uploaded_at: time }])),
    ).resolves.toEqual({ status: 422, code: 'VALIDATION_ERROR' });
    expect(db.users.find((u) => u.id === 'u-riya')!.verification_status).toBe('PENDING');
  });

  it.each([
    ['missing', { expected_id_card_uploaded_at: '2026-01-01T09:00:00+05:30' }],
    ['null', { user_id: null, expected_id_card_uploaded_at: '2026-01-01T09:00:00+05:30' }],
    ['a number', { user_id: 7, expected_id_card_uploaded_at: '2026-01-01T09:00:00+05:30' }],
    ['not an object', 'u-riya'],
    ['null itself', null],
  ])(
    'refuses a student entry whose user_id is %s with 422 (never a 200 without an id)',
    async (_l, entry) => {
      as('reception_admin');
      await expect(
        errorOf(
          send([{ user_id: 'u-riya', expected_id_card_uploaded_at: photoTime('u-riya') }, entry]),
        ),
      ).resolves.toEqual({ status: 422, code: 'VALIDATION_ERROR' });
      // Nothing in the batch is approved when the request itself is malformed.
      expect(db.users.find((u) => u.id === 'u-riya')!.verification_status).toBe('PENDING');
    },
  );
});
