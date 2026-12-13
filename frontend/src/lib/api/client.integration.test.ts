import { http, HttpResponse } from 'msw';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import { db, resetDb } from '@/mocks/db';
import { server } from '@/mocks/node';
import { setPersonaId } from '@/mocks/personas';
import { api, ensureMockCsrfCookie, MOCK_CSRF_TOKEN } from '@/mocks/utils';
import { apiFetch, isApiError } from './client';
import { createBooking, getSlots } from './endpoints';

/*
 * apiFetch against the MSW mock backend (node server), persona "Student – approved", mock clock
 * 2:20 PM IST: the CSRF header, the one-retry rule and that a booking is created at most once.
 */
beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
afterEach(() => server.resetHandlers());
afterAll(() => server.close());

const requests: string[] = [];
const tokens: (string | null)[] = [];
server.events.on('request:start', ({ request }) => {
  requests.push(`${request.method} ${new URL(request.url).pathname}`);
  tokens.push(request.headers.get('X-CSRF-Token'));
});

function clearCsrfCookie() {
  document.cookie = 'csrf_token=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/';
}

beforeEach(() => {
  resetDb();
  setPersonaId('student_approved');
  clearCsrfCookie();
  ensureMockCsrfCookie();
  requests.length = 0;
  tokens.length = 0;
});

async function bookableSlot() {
  const grid = await getSlots(1);
  const slot = grid.venues[0].slots.find((s) => s.state === 'open' || s.state === 'last')!;
  return { venue_id: grid.venues[0].venue_id, start_time: slot.start, end_time: slot.end };
}

const myConfirmed = () =>
  db.bookings.filter((b) => b.user_id === 'u-student-approved' && b.status === 'CONFIRMED').length;

describe('apiFetch with the mock backend', () => {
  it('a mutation with the cookie passes the double-submit check; GETs send no token', async () => {
    const before = myConfirmed();
    const booking = await createBooking(await bookableSlot());
    expect(booking.status).toBe('CONFIRMED');
    expect(myConfirmed()).toBe(before + 1);
    expect(requests).toEqual(['GET /api/v1/slots', 'POST /api/v1/bookings']);
    expect(tokens).toEqual([null, MOCK_CSRF_TOKEN]);
  });

  it('a missing cookie: one GET /me, one retry, then CSRF_FAILED, and nothing is booked', async () => {
    const input = await bookableSlot();
    clearCsrfCookie();
    requests.length = 0;
    const before = myConfirmed();
    const error = await createBooking(input).catch((e: unknown) => e);
    expect(isApiError(error, 'CSRF_FAILED')).toBe(true);
    expect(requests).toEqual(['POST /api/v1/bookings', 'GET /api/v1/me', 'POST /api/v1/bookings']);
    expect(myConfirmed()).toBe(before);
  });

  it('when GET /me re-issues the cookie (#27), the retry books exactly once', async () => {
    server.use(
      http.get(api('/me'), () => {
        document.cookie = `csrf_token=${MOCK_CSRF_TOKEN}; path=/`;
        return HttpResponse.json({});
      }),
    );
    const input = await bookableSlot();
    clearCsrfCookie();
    requests.length = 0;
    const before = myConfirmed();
    const booking = await createBooking(input);
    expect(booking.status).toBe('CONFIRMED');
    expect(requests).toEqual(['POST /api/v1/bookings', 'GET /api/v1/me', 'POST /api/v1/bookings']);
    expect(myConfirmed()).toBe(before + 1);
  });

  it('a booking whose response is lost is not sent again (no duplicate on the server)', async () => {
    const input = await bookableSlot();
    let applied = 0;
    server.use(
      http.post(api('/bookings'), () => {
        applied += 1; // the server did the work, then the connection dropped
        return HttpResponse.error();
      }),
    );
    const error = await createBooking(input).catch((e: unknown) => e);
    expect(isApiError(error, 'NETWORK_ERROR')).toBe(true);
    expect(applied).toBe(1);
  });

  it('a malformed cookie never throws in the client: raw value sent, or CSRF_FAILED', async () => {
    const input = await bookableSlot();
    clearCsrfCookie();
    document.cookie = 'csrf_token=%E2%82%AC; path=/'; // decodes to non-ASCII: no header at all
    const error = await apiFetch('/bookings', { method: 'POST', body: input }).catch(
      (e: unknown) => e,
    );
    expect(isApiError(error, 'CSRF_FAILED')).toBe(true);
    clearCsrfCookie();
    tokens.length = 0;
    document.cookie = 'csrf_token=%E0%A4%A; path=/'; // broken encoding: sent raw, as compared
    await expect(createBooking(input)).resolves.toMatchObject({ status: 'CONFIRMED' });
    expect(tokens).toEqual(['%E0%A4%A']);
  });
});
