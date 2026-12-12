import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import { apiFetch, isApiError } from '@/lib/api/client';
import { createBooking, getMe, getSlots, getStaffHome } from '@/lib/api/endpoints';
import type { Me, SlotGrid } from '@/lib/api/types';
import { resetDb } from './db';
import { server } from './node';
import { setPersonaId, setSimulateRace, type PersonaId } from './personas';
import { ensureMockCsrfCookie } from './utils';

/** Smoke tests for the foundation's mock backend (shared by every page agent). */
beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
afterEach(() => server.resetHandlers());
afterAll(() => server.close());
beforeEach(() => {
  resetDb();
  ensureMockCsrfCookie();
});

function as(persona: PersonaId) {
  setPersonaId(persona);
}

async function errorOf(promise: Promise<unknown>) {
  try {
    await promise;
  } catch (error) {
    if (isApiError(error)) return { status: error.status, code: error.code };
    throw error;
  }
  throw new Error('expected the request to fail');
}

describe('GET /me', () => {
  it('returns the persona, with lowercase permissions for staff and [] for students', async () => {
    as('student_approved');
    const student = (await getMe()) as Me;
    expect(student.role).toBe('student');
    expect(student.permissions).toEqual([]);

    as('reception_admin');
    const reception = (await getMe()) as Me;
    expect(reception.permissions).toEqual(
      expect.arrayContaining([
        'view_dashboard',
        'view_bookings',
        'manage_bookings',
        'review_ids',
        'view_history',
        'block_courts',
      ]),
    );
  });

  it('returns null when signed out', async () => {
    as('signed_out');
    await expect(getMe()).resolves.toBeNull();
  });
});

describe('student booking', () => {
  it('derives per-user slot states', async () => {
    as('student_approved');
    const grid: SlotGrid = await getSlots(2);
    const states = grid.venues.flatMap((court) => court.slots.map((slot) => slot.state));
    expect(states).toContain('mine');
    expect(states).toContain('limit');
    expect(grid.venues[0]).toHaveProperty('name');
  });

  it('requires the CSRF header on mutations', async () => {
    as('student_approved');
    const response = await fetch(new URL('/api/v1/bookings', location.href), {
      method: 'POST',
      body: '{}',
    });
    expect(response.status).toBe(403);
    await expect(response.json()).resolves.toMatchObject({ error_code: 'CSRF_FAILED' });
  });

  it('books one spot, then refuses a second spot in the same slot', async () => {
    as('student_approved');
    const grid = await getSlots(1);
    const court = grid.venues[0];
    const open = court.slots.find((slot) => slot.state === 'open' || slot.state === 'last')!;
    const booking = await createBooking({
      venue_id: court.venue_id,
      start_time: open.start,
      end_time: open.end,
    });
    expect(booking.status).toBe('CONFIRMED');
    expect(booking.capacity).toBe(4);
    await expect(
      errorOf(
        createBooking({ venue_id: court.venue_id, start_time: open.start, end_time: open.end }),
      ),
    ).resolves.toEqual({ status: 409, code: 'ALREADY_BOOKED_THIS_SLOT' });
  });

  it('answers 409 SLOT_FULL when the last spot goes first (dev race toggle)', async () => {
    as('student_approved');
    setSimulateRace(true);
    const grid = await getSlots(1);
    const court = grid.venues.find((c) => c.slots.some((s) => s.state === 'last'))!;
    const last = court.slots.find((slot) => slot.state === 'last')!;
    await expect(
      errorOf(
        createBooking({ venue_id: court.venue_id, start_time: last.start, end_time: last.end }),
      ),
    ).resolves.toEqual({ status: 409, code: 'SLOT_FULL' });
  });
});

describe('staff', () => {
  it('leaves Home cards out by role', async () => {
    as('super_admin');
    const sa = await getStaffHome();
    expect(sa.ids_waiting).toBe(7);
    expect(sa.upcoming_blocks).toBeDefined();

    as('reception_admin');
    const ra = await getStaffHome();
    expect(ra.ids_waiting).toBe(7);
    expect(ra.upcoming_blocks).toBeDefined(); // #147: reception blocks courts, so the card data is included

    as('view_only');
    const vo = await getStaffHome();
    expect(vo.ids_waiting).toBeUndefined();
    expect(vo.today).toBeDefined();
  });

  it('refuses staff without the permission (FORBIDDEN_ROLE) and students (FORBIDDEN)', async () => {
    as('reception_admin');
    await expect(errorOf(apiFetch('/admin/settings'))).resolves.toEqual({
      status: 403,
      code: 'FORBIDDEN_ROLE',
    });
    as('student_approved');
    await expect(errorOf(getStaffHome())).resolves.toEqual({ status: 403, code: 'FORBIDDEN' });
  });

  it('answers 501 for endpoints no page agent has written yet', async () => {
    as('super_admin');
    await expect(errorOf(apiFetch('/admin/not-a-real-endpoint'))).resolves.toEqual({
      status: 501,
      code: 'NOT_IMPLEMENTED',
    });
  });
});
