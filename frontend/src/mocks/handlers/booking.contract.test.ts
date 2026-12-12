import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import { apiFetch, isApiError, type ApiError } from '@/lib/api/client';
import { createBooking, getSlots, getSports } from '@/lib/api/endpoints';
import type { Slot } from '@/lib/api/types';
import { istDateTime } from '@/lib/time';
import { mockToday } from '../clock';
import { db, newId, resetDb } from '../db';
import { server } from '../node';
import { setPersonaId } from '../personas';
import { ensureMockCsrfCookie } from '../utils';

/*
 * The booking mocks must answer like the real API: GET /sports and GET /slots (#165, on main) and
 * POST /bookings (#169): the same keys, the same error codes in the same order of checks.
 * Persona "Student – approved" (Ananya), mock clock 2:20 PM IST; Practice blocks Courts 1–2 at 6 PM.
 */
beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
afterEach(() => server.resetHandlers());
afterAll(() => server.close());
beforeEach(() => {
  resetDb();
  setPersonaId('student_approved');
  ensureMockCsrfCookie();
});

const today = () => mockToday();
const at = (hhmm: string) => istDateTime(today(), hhmm);
const IST = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}:\d{2}(\.\d{6})?\+05:30$/;

async function failure(promise: Promise<unknown>): Promise<ApiError> {
  try {
    await promise;
  } catch (error) {
    if (isApiError(error)) return error;
    throw error;
  }
  throw new Error('expected the request to fail');
}

function addMyBooking(venueId: number, start: string, end: string) {
  db.bookings.push({
    id: newId('b'),
    user_id: 'u-student-approved',
    venue_id: venueId,
    sport_id: db.venues.find((v) => v.id === venueId)!.sport_id,
    booking_date: today(),
    start_time: start,
    end_time: end,
    status: 'CONFIRMED',
    cancellation_reason: null,
    spot_no: 1,
    created_at: at('08:00'),
    no_show_at: null,
    no_show_by_name: null,
  });
}

function addBlock(venueId: number, start: string, end: string, reason: string) {
  db.blocks.push({
    id: newId('blk'),
    venue_id: venueId,
    recurrence_group_id: null,
    recurrence: null,
    block_date: today(),
    start_time: start,
    end_time: end,
    reason,
    created_by_name: 'Sonia Mehta',
    created_at: at('07:00'),
  });
}

const slotAt = (slots: Slot[], hhmm: string) =>
  slots.find((s) => Date.parse(s.start) === Date.parse(at(hhmm)))!;

describe('GET /slots (#165)', () => {
  it('sends exactly the real keys, with server_time and slot times in IST (+05:30)', async () => {
    const grid = await getSlots(1);
    expect(Object.keys(grid).sort()).toEqual(['date', 'server_time', 'sport_id', 'venues']);
    expect(grid.server_time).toMatch(IST);
    expect(Object.keys(grid.venues[0]).sort()).toEqual(['capacity', 'name', 'slots', 'venue_id']);
    const slot = grid.venues[0].slots[0];
    expect(Object.keys(slot).sort()).toEqual(
      [
        'block_reason',
        'booked_count',
        'capacity',
        'end',
        'is_mine',
        'my_booking_id',
        'spots_left',
        'start',
        'state',
      ].sort(),
    );
    expect(slot.start).toMatch(IST);
    expect(slot.end).toMatch(IST);
  });

  it('lists courts by name, then id', async () => {
    db.venues.push({ id: 99, sport_id: 1, name: 'Court 0', capacity: 4, is_active: true });
    const grid = await getSlots(1);
    expect(grid.venues.map((v) => v.name)).toEqual([
      'Court 0',
      'Court 1',
      'Court 2',
      'Court 3',
      'Court 4',
    ]);
  });

  it('state precedence is blocked > mine > past > full > limit > last > open', async () => {
    addBlock(3, at('10:00'), at('11:00'), 'Coaching'); // over and blocked
    addMyBooking(4, at('10:00'), at('11:00')); // over and mine
    addMyBooking(1, at('18:00'), at('19:00')); // mine and blocked (Practice)
    const grid = await getSlots(1);
    const court = (id: number) => grid.venues.find((v) => v.venue_id === id)!.slots;
    expect(slotAt(court(3), '10:00')).toMatchObject({ state: 'blocked', block_reason: 'Coaching' });
    expect(slotAt(court(4), '10:00')).toMatchObject({ state: 'mine', is_mine: true });
    expect(slotAt(court(1), '18:00')).toMatchObject({ state: 'blocked', is_mine: true });
  });

  it.each([
    ['no sport_id', ''],
    ['a word', '?sport_id=abc'],
    ['a decimal', '?sport_id=1.5'],
    ['past INTEGER range', `?sport_id=${2 ** 31}`],
    ['a malformed date', '?sport_id=1&date=12-12-2026'],
    ['an impossible date', '?sport_id=1&date=2026-02-30'],
  ])('%s is 422 VALIDATION_ERROR, as FastAPI answers', async (_name, query) => {
    const error = await failure(apiFetch(`/slots${query}`));
    expect(error).toMatchObject({ status: 422, code: 'VALIDATION_ERROR' });
    expect(Array.isArray((error.details as { errors?: unknown }).errors)).toBe(true);
  });

  it('an unknown or closed sport is 404 NOT_FOUND; a day outside the window 400 INVALID_WINDOW', async () => {
    expect(await failure(getSlots(999))).toMatchObject({ status: 404, code: 'NOT_FOUND' });
    db.sports.find((s) => s.id === 3)!.is_active = false;
    expect(await failure(getSlots(3))).toMatchObject({ status: 404, code: 'NOT_FOUND' });
    expect(await failure(getSlots(1, '2001-01-01'))).toMatchObject({
      status: 400,
      code: 'INVALID_WINDOW',
    });
  });
});

describe('GET /sports (#165)', () => {
  it('sends active sports by name with exactly { id, name, capacity } courts', async () => {
    const sports = await getSports();
    expect(sports.map((s) => s.name)).toEqual(['Badminton', 'Table tennis', 'Tennis']);
    expect(Object.keys(sports[0]).sort()).toEqual(
      ['daily_quota_override', 'id', 'name', 'slot_duration_override', 'venues'].sort(),
    );
    expect(Object.keys(sports[0].venues[0]).sort()).toEqual(['capacity', 'id', 'name']);
  });
});

describe('POST /bookings (#169)', () => {
  const fourPm = () => ({ venue_id: 1, start_time: at('16:00'), end_time: at('17:00') });

  it('answers 201 with exactly the BookingOut keys, times in IST', async () => {
    const booking = await createBooking(fourPm());
    expect(Object.keys(booking).sort()).toEqual(
      [
        'booked_count',
        'booking_date',
        'cancellation_reason',
        'capacity',
        'created_at',
        'end_time',
        'id',
        'sport_id',
        'sport_name',
        'spot_no',
        'start_time',
        'status',
        'user_id',
        'venue_id',
        'venue_name',
      ].sort(),
    );
    expect(booking).toMatchObject({ booking_date: today(), spot_no: 2, status: 'CONFIRMED' });
    for (const key of ['start_time', 'end_time', 'created_at'] as const) {
      expect(booking[key]).toMatch(IST);
    }
    expect(booking.start_time).toBe(at('16:00')); // no fraction when there is none, like Pydantic
  });

  it('an unknown court is 404 NOT_FOUND', async () => {
    expect(await failure(createBooking({ ...fourPm(), venue_id: 999 }))).toMatchObject({
      status: 404,
      code: 'NOT_FOUND',
    });
  });

  it.each([
    ['not a generated slot', at('16:30'), at('17:30')],
    ['start after end', at('17:00'), at('16:00')],
    ['zero length', at('16:00'), at('16:00')],
  ])('%s is 400 INVALID_WINDOW', async (_name, start_time, end_time) => {
    expect(await failure(createBooking({ venue_id: 1, start_time, end_time }))).toMatchObject({
      status: 400,
      code: 'INVALID_WINDOW',
    });
  });

  it('a closed court or closed sport is 409 SLOT_UNAVAILABLE without a block reason', async () => {
    db.venues.find((v) => v.id === 1)!.is_active = false;
    const closedCourt = await failure(createBooking(fourPm()));
    expect(closedCourt).toMatchObject({ status: 409, code: 'SLOT_UNAVAILABLE' });
    expect(closedCourt.details).toBeUndefined();
    resetDb();
    db.sports.find((s) => s.id === 1)!.is_active = false;
    expect(await failure(createBooking(fourPm()))).toMatchObject({
      status: 409,
      code: 'SLOT_UNAVAILABLE',
    });
  });

  it('a block is checked before the time: a blocked slot that is over is SLOT_UNAVAILABLE', async () => {
    addBlock(3, at('10:00'), at('11:00'), 'Coaching');
    const error = await failure(
      createBooking({ venue_id: 3, start_time: at('10:00'), end_time: at('11:00') }),
    );
    expect(error).toMatchObject({ status: 409, code: 'SLOT_UNAVAILABLE' });
    expect(error.details).toEqual({ block_reason: 'Coaching' });
  });

  it('verification is checked before the court: a day after verified_until is ACCOUNT_UNVERIFIED', async () => {
    db.users.find((u) => u.id === 'u-student-approved')!.verified_until = '2001-01-01';
    db.venues.find((v) => v.id === 1)!.is_active = false;
    expect(await failure(createBooking(fourPm()))).toMatchObject({
      status: 403,
      code: 'ACCOUNT_UNVERIFIED',
    });
  });

  it.each([
    ['no venue_id', () => ({ start_time: at('16:00'), end_time: at('17:00') })],
    ['a string venue_id', () => ({ ...fourPm(), venue_id: 'one' })],
    [
      'times without an offset',
      () => ({ venue_id: 1, start_time: `${today()}T16:00:00`, end_time: `${today()}T17:00:00` }),
    ],
    ['an extra field (spot_no)', () => ({ ...fourPm(), spot_no: 1 })],
    ['a venue_id past INTEGER range', () => ({ ...fourPm(), venue_id: 2 ** 31 })],
    ['a negative venue_id past INTEGER range', () => ({ ...fourPm(), venue_id: -(2 ** 31) - 1 })],
    ['not an object', () => [fourPm()]],
  ])('%s is 422 VALIDATION_ERROR', async (_name, body) => {
    const before = db.bookings.length;
    const error = await failure(apiFetch('/bookings', { method: 'POST', body: body() }));
    expect(error).toMatchObject({ status: 422, code: 'VALIDATION_ERROR' });
    expect(db.bookings.length).toBe(before);
  });

  it('staff get 403 FORBIDDEN_ROLE before the body is looked at', async () => {
    setPersonaId('super_admin');
    expect(
      await failure(apiFetch('/bookings', { method: 'POST', body: { nonsense: true } })),
    ).toMatchObject({ status: 403, code: 'FORBIDDEN_ROLE' });
  });
});
