import { QueryClientProvider } from '@tanstack/react-query';
import { renderHook, waitFor } from '@testing-library/react';
import { type ReactNode } from 'react';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import { SessionContext } from '@/auth/sessionContext';
import type { Me } from '@/lib/api/types';
import { db, resetDb } from '@/mocks/db';
import { server } from '@/mocks/node';
import { setPersonaId } from '@/mocks/personas';
import { findUser, toMe } from '@/mocks/rules';
import { createTestQueryClient, makeSession } from '@/test/utils';
import { useBlockRules } from './hooks';

beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
afterEach(() => server.resetHandlers());
afterAll(() => server.close());
beforeEach(() => resetDb());

const USER_ID: Record<'super_admin' | 'reception_admin', string> = {
  super_admin: 'u-sonia',
  reception_admin: 'u-ravi',
};

/** `useBlockRules()` for a staff member, with `GET /me` settings as the API would send them. */
function rulesFor(
  persona: 'super_admin' | 'reception_admin',
  settings: Partial<Record<string, unknown>> = {},
) {
  setPersonaId(persona);
  const base = toMe(findUser(USER_ID[persona])!);
  // Bad values on purpose (0, a string, …): the API's type is not enforced here.
  const me: Me = { ...base, settings: { ...base.settings, ...settings } };
  const queryClient = createTestQueryClient();
  const wrapper = ({ children }: { children: ReactNode }) => (
    <QueryClientProvider client={queryClient}>
      <SessionContext value={makeSession(me)}>{children}</SessionContext>
    </QueryClientProvider>
  );
  return renderHook(() => useBlockRules(), { wrapper });
}

describe('useBlockRules: the longest repeating block', () => {
  it("a Reception admin gets the Super admin's limit from /me (they can't read /admin/settings)", async () => {
    db.settings.max_block_series_days = 90;
    const { result } = rulesFor('reception_admin', { max_block_series_days: 90 });
    expect(result.current.maxSeriesDays).toBe(90);
    await waitFor(() => expect(result.current.serverTime).toBeDefined());
    expect(result.current.maxSeriesDays).toBe(90);
  });

  it('falls back to the documented 183 days while /me does not send it (before #174)', async () => {
    const { result } = rulesFor('reception_admin', { max_block_series_days: undefined });
    await waitFor(() => expect(result.current.serverTime).toBeDefined());
    expect(result.current.maxSeriesDays).toBe(183);
  });

  it('a Super admin uses Booking rules (GET /admin/settings) once loaded', async () => {
    db.settings.max_block_series_days = 60;
    const { result } = rulesFor('super_admin', { max_block_series_days: 183 });
    await waitFor(() => expect(result.current.maxSeriesDays).toBe(60));
  });

  it('ignores a limit that is not a whole number of days of at least 1 (0 would refuse every series)', async () => {
    for (const bad of [0, -7, 1.5, Number.NaN, null, '90']) {
      const { result, unmount } = rulesFor('reception_admin', { max_block_series_days: bad });
      await waitFor(() => expect(result.current.serverTime).toBeDefined());
      expect(result.current.maxSeriesDays).toBe(183);
      unmount();
    }
  });

  it('ignores a zero limit from Booking rules too', async () => {
    db.settings.max_block_series_days = 0;
    const { result } = rulesFor('super_admin', { max_block_series_days: 0 });
    await waitFor(() => expect(result.current.serverTime).toBeDefined());
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(result.current.maxSeriesDays).toBe(183);
  });
});
