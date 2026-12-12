import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import { isApiError } from '@/lib/api/client';
import { cancelBooking, createBooking, getMyBookings, getSlots } from '@/lib/api/endpoints';
import { addDays, addMinutes } from '@/lib/time';
import { mockNow, mockToday } from '../clock';
import { db, resetDb } from '../db';
import { cancelWindow } from '../rules';
import { server } from '../node';
import { ensureMockCsrfCookie } from '../utils';

/** Booking mock rules (persona "Student – approved", clock 2:20 PM). */
beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
afterEach(() => server.resetHandlers());
afterAll(() => server.close());
beforeEach(() => {
  resetDb();
  ensureMockCsrfCookie();
});

async function errorCode(promise: Promise<unknown>) {
  try {
    await promise;
  } catch (error) {
    if (isApiError(error)) return error.code;
    throw error;
  }
  throw new Error('expected the request to fail');
}

/** Book Badminton Court 1 at 2 PM — already running at 2:20 PM (a walk-in). */
async function bookWalkIn() {
  const grid = await getSlots(1);
  const slot = grid.venues[0].slots.find((s) => s.start.includes('T14:00'))!;
  expect(slot.state).toBe('last');
  return createBooking({ venue_id: 1, start_time: slot.start, end_time: slot.end });
}

describe('self-cancel grace window (Rule 6: 3 minutes while now < end_time)', () => {
  it('lets a walk-in booking made mid-slot be undone', async () => {
    const booking = await bookWalkIn();
    // The real BookingOut has no undo_until: the window is created_at + 3 min (not capped at the
    // start time), computed by the client and by the mock server.
    expect(booking.undo_until).toBeUndefined();
    const stored = db.bookings.find((b) => b.id === booking.id)!;
    expect(cancelWindow(stored).undoUntil.getTime()).toBe(
      addMinutes(booking.created_at, 3).getTime(),
    );
    const cancelled = await cancelBooking(booking.id);
    expect(cancelled.status).toBe('CANCELLED_BY_USER');
  });

  it('refuses once the grace window is over and the cutoff has passed', async () => {
    const booking = await bookWalkIn();
    db.bookings.find((b) => b.id === booking.id)!.created_at = addMinutes(
      booking.created_at,
      -10,
    ).toISOString();
    await expect(errorCode(cancelBooking(booking.id))).resolves.toBe('CANCELLATION_WINDOW_CLOSED');
  });

  it('with cutoff 0 allows cancelling strictly before the start, not once it has started', async () => {
    db.settings.self_cancel_cutoff_mins = 0;
    const booking = db.bookings.find(
      (b) => b.user_id === 'u-student-approved' && b.booking_date === mockToday(),
    )!;
    // Grace long over (booked at 10:05). One minute before the start: allowed.
    booking.start_time = addMinutes(mockNow(), 1).toISOString();
    booking.end_time = addMinutes(mockNow(), 61).toISOString();
    expect(cancelWindow(booking).canCancel).toBe(true);
    // Just started (cutoff 0 does not stretch past the start): refused.
    booking.start_time = addMinutes(mockNow(), -1).toISOString();
    expect(cancelWindow(booking).canCancel).toBe(false);
    await expect(errorCode(cancelBooking(booking.id))).resolves.toBe('CANCELLATION_WINDOW_CLOSED');
  });

  it('refuses with CANCELLATION_WINDOW_CLOSED when staff already changed the booking', async () => {
    const booking = await bookWalkIn();
    db.bookings.find((b) => b.id === booking.id)!.status = 'NO_SHOW';
    await expect(errorCode(cancelBooking(booking.id))).resolves.toBe('CANCELLATION_WINDOW_CLOSED');
  });

  it('answers FEATURE_DISABLED when self-cancellation is off', async () => {
    const booking = await bookWalkIn();
    db.settings.enable_self_cancellation = false;
    await expect(errorCode(cancelBooking(booking.id))).resolves.toBe('FEATURE_DISABLED');
  });
});

describe('booking window and My bookings', () => {
  it('rejects days outside [today, today + advance_booking_days]', async () => {
    await expect(errorCode(getSlots(1, addDays(mockToday(), -1)))).resolves.toBe('INVALID_WINDOW');
    await expect(errorCode(getSlots(1, addDays(mockToday(), 1)))).resolves.toBe('INVALID_WINDOW');
    db.settings.advance_booking_days = 1;
    const tomorrow = await getSlots(1, addDays(mockToday(), 1));
    expect(tomorrow.date).toBe(addDays(mockToday(), 1));
  });

  it('returns upcoming, past and the server time', async () => {
    const mine = await getMyBookings();
    expect(mine.upcoming.map((b) => b.venue_name)).toEqual(['Table 1']);
    expect(mine.past.some((b) => b.status === 'CANCELLED_BY_ADMIN')).toBe(true);
    expect(mine.server_time).toEqual(expect.any(String));
  });
});
