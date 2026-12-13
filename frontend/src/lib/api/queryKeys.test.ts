import { QueryClient } from '@tanstack/react-query';
import { describe, expect, it } from 'vitest';
import { invalidateBookingData } from './queries';
import { queryKeys } from './queryKeys';

describe('queryKeys', () => {
  it('nests every grid under its root so a prefix invalidates them all', () => {
    expect(queryKeys.slots.grid(1, '2026-12-11').slice(0, 1)).toEqual(queryKeys.slots.all);
    expect(queryKeys.quota.byDate().slice(0, 1)).toEqual(queryKeys.quota.all);
    expect(queryKeys.admin.today({ sport_id: 2 }).slice(0, 2)).toEqual(queryKeys.admin.bookingsAll);
    expect(queryKeys.admin.roster({ venue_id: 1, start: 'x' }).slice(0, 2)).toEqual(
      queryKeys.admin.bookingsAll,
    );
    expect(queryKeys.admin.users({ status: 'PENDING' }).slice(0, 2)).toEqual(
      queryKeys.admin.usersAll,
    );
    expect(queryKeys.admin.blocks().slice(0, 2)).toEqual(queryKeys.admin.blocksAll);
    expect(queryKeys.admin.history().slice(0, 2)).toEqual(queryKeys.admin.historyAll);
    expect(queryKeys.admin.audit().slice(0, 2)).toEqual(queryKeys.admin.auditAll);
  });

  it('keeps "today" and an explicit date apart, and a missing sport distinct from sport 0', () => {
    expect(queryKeys.slots.grid(1)).toEqual(['slots', 1, 'today']);
    expect(queryKeys.slots.grid(undefined)).toEqual(['slots', null, 'today']);
    expect(queryKeys.slots.grid(1, '2026-12-12')).not.toEqual(queryKeys.slots.grid(1));
    expect(queryKeys.quota.byDate('2026-12-12')).toEqual(['quota', '2026-12-12']);
  });
});

describe('invalidateBookingData (no stale data after a booking or cancel)', () => {
  it('marks slot grids, quota and My bookings stale, and nothing else', async () => {
    const client = new QueryClient();
    const keys = [
      queryKeys.slots.grid(1),
      queryKeys.slots.grid(2, '2026-12-12'),
      queryKeys.quota.byDate(),
      queryKeys.myBookings,
      queryKeys.me,
      queryKeys.sports,
    ];
    for (const key of keys) client.setQueryData(key, { x: 1 });
    await invalidateBookingData(client);
    const stale = keys.map((key) => client.getQueryState(key)?.isInvalidated);
    expect(stale).toEqual([true, true, true, true, false, false]);
  });
});
