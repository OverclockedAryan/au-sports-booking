import { QueryClientProvider, type QueryClient } from '@tanstack/react-query';
import { configure, render, screen, waitFor } from '@testing-library/react';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { ToastProvider } from '@/components/ui';
import { queryKeys } from '@/lib/api/queryKeys';
import { db, resetDb } from '@/mocks/db';
import { server } from '@/mocks/node';
import { setPersonaId, type PersonaId } from '@/mocks/personas';
import { ensureMockCsrfCookie } from '@/mocks/utils';
import { routes } from '@/router';
import { createTestQueryClient } from '@/test/utils';

/*
 * The whole app (real routes, SessionProvider, guards, useSessionEvents) against the MSW mock
 * backend: what a student or staff member sees when the session ends or their role changes while
 * a page is open.
 */
vi.setConfig({ testTimeout: 20_000 });
configure({ asyncUtilTimeout: 5_000 });
beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
afterEach(() => server.resetHandlers());
afterAll(() => server.close());
beforeEach(() => {
  resetDb();
  ensureMockCsrfCookie();
});

function renderApp(path: string, persona: PersonaId) {
  setPersonaId(persona);
  const queryClient = createTestQueryClient();
  const router = createMemoryRouter(routes, { initialEntries: [path] });
  render(
    <QueryClientProvider client={queryClient}>
      <ToastProvider>
        <RouterProvider router={router} />
      </ToastProvider>
    </QueryClientProvider>,
  );
  const where = () => router.state.location.pathname + router.state.location.search;
  return { router, queryClient, where };
}

/** Refetch every query except GET /me, as the polls and focus refetches would. */
const refetchPages = (queryClient: QueryClient) =>
  queryClient.invalidateQueries({ predicate: (q) => q.queryKey[0] !== queryKeys.me[0] });

describe('session ends while a page is open (401 mid-flow)', () => {
  it('many failing requests give one toast and /login?next=<path and query>', async () => {
    const { queryClient, where } = renderApp('/my-bookings?tab=past', 'student_approved');
    await screen.findByRole('heading', { name: 'My bookings', level: 1 });
    expect(queryClient.getQueryCache().getAll().length).toBeGreaterThan(1);

    setPersonaId('signed_out'); // the API now answers 401 to everything
    await refetchPages(queryClient);
    await refetchPages(queryClient);

    await waitFor(() => expect(where()).toBe('/login?next=%2Fmy-bookings%3Ftab%3Dpast'));
    expect(screen.getAllByText('Your session has ended. Please sign in again.')).toHaveLength(1);
    expect(queryClient.getQueryData(queryKeys.me)).toBeNull();
    // Nothing of the old session stays cached.
    expect(
      queryClient
        .getQueryCache()
        .getAll()
        .filter((q) => q.queryKey[0] !== queryKeys.me[0]),
    ).toEqual([]);
  });
});

describe('role changed while signed in (403 FORBIDDEN_ROLE)', () => {
  it('a Reception admin who loses ID checks is told and sent home, and the link disappears', async () => {
    const { queryClient, where } = renderApp('/admin/verifications', 'reception_admin');
    await screen.findByRole('heading', { name: 'ID checks', level: 1 });

    db.settings.id_approver_roles = ['super_admin']; // a Super admin changes the setting
    await refetchPages(queryClient);

    await waitFor(() => expect(where()).toBe('/admin'));
    expect(
      await screen.findByText(
        "You don't have access to this. Ask a Super admin if something needs fixing.",
      ),
    ).toBeInTheDocument();
    await waitFor(() =>
      expect(screen.queryByRole('link', { name: /ID checks/ })).not.toBeInTheDocument(),
    );
  });
});

describe('a student on a staff URL (403 FORBIDDEN)', () => {
  it('is sent to /book by the guard without calling staff endpoints', async () => {
    const seen: string[] = [];
    server.events.on('request:start', ({ request }) => {
      seen.push(new URL(request.url).pathname);
    });
    const { where } = renderApp('/admin/settings', 'student_approved');
    await waitFor(() => expect(where()).toBe('/book'));
    expect(seen.some((p) => p.startsWith('/api/v1/admin'))).toBe(false);
    server.events.removeAllListeners('request:start');
  });
});
