import { QueryClientProvider } from '@tanstack/react-query';
import { configure, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http } from 'msw';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { ToastProvider } from '@/components/ui';
import { db, resetDb } from '@/mocks/db';
import { server } from '@/mocks/node';
import { setPersonaId } from '@/mocks/personas';
import { api, ensureMockCsrfCookie } from '@/mocks/utils';
import { routes } from '@/router';
import { createTestQueryClient } from '@/test/utils';

/*
 * Booking through the whole app (real routes, SessionProvider, guards, useSessionEvents) with the
 * MSW mock backend: the session or the role changes between opening the sheet and confirming.
 */
vi.setConfig({ testTimeout: 20_000 });
configure({ asyncUtilTimeout: 5_000 });
beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
afterEach(() => server.resetHandlers());
afterAll(() => server.close());
beforeEach(() => {
  resetDb();
  ensureMockCsrfCookie();
  setPersonaId('student_approved');
});

function renderApp(path: string) {
  const user = userEvent.setup();
  const router = createMemoryRouter(routes, { initialEntries: [path] });
  render(
    <QueryClientProvider client={createTestQueryClient()}>
      <ToastProvider>
        <RouterProvider router={router} />
      </ToastProvider>
    </QueryClientProvider>,
  );
  const where = () => router.state.location.pathname + router.state.location.search;
  return { user, where };
}

async function openFourPm(user: ReturnType<typeof userEvent.setup>) {
  await user.click(
    await screen.findByRole('button', { name: '4:00 PM, Court 1, 3 left, 1 of 4 spots booked' }),
  );
  return screen.findByRole('dialog', { name: 'Book your spot?' });
}

describe('booking when the session ended in the meantime (401 mid-flow)', () => {
  it('goes to /login?next=/book?sport=1 with one toast and books nothing', async () => {
    const { user, where } = renderApp('/book?sport=1');
    const dialog = await openFourPm(user);
    const before = db.bookings.length;
    setPersonaId('signed_out'); // the cookie expired while the sheet was open
    await user.click(within(dialog).getByRole('button', { name: 'Book my spot' }));
    await waitFor(() => expect(where()).toBe('/login?next=%2Fbook%3Fsport%3D1'));
    expect(screen.getAllByText('Your session has ended. Please sign in again.')).toHaveLength(1);
    expect(db.bookings.length).toBe(before);
  });
});

describe('booking after the account became staff (403 FORBIDDEN_ROLE)', () => {
  it('refetches /me, says so and sends them to /admin', async () => {
    const { user, where } = renderApp('/book');
    const dialog = await openFourPm(user);
    db.users.find((u) => u.id === 'u-student-approved')!.role = 'view_only';
    await user.click(within(dialog).getByRole('button', { name: 'Book my spot' }));
    await waitFor(() => expect(where()).toBe('/admin'));
    expect(
      await screen.findByText(
        "You don't have access to this. Ask a Super admin if something needs fixing.",
      ),
    ).toBeInTheDocument();
  });
});

describe('booking after the access was revoked (403 ACCOUNT_UNVERIFIED)', () => {
  it('refetches /me and the guard moves the student to their status page', async () => {
    const { user, where } = renderApp('/book');
    const dialog = await openFourPm(user);
    const ananya = db.users.find((u) => u.id === 'u-student-approved')!;
    ananya.verification_status = 'REVOKED';
    await user.click(within(dialog).getByRole('button', { name: 'Book my spot' }));
    // Book a court stays readable for a revoked student, with the banner back to /rejected.
    expect(await screen.findByRole('link', { name: 'See my status' })).toHaveAttribute(
      'href',
      '/rejected',
    );
    expect(where()).toBe('/book');
  });
});

describe('a CSRF failure while booking', () => {
  it('is retried once after GET /me and books exactly once when the cookie comes back', async () => {
    let posts = 0;
    server.events.on('request:start', ({ request }) => {
      if (request.method === 'POST' && new URL(request.url).pathname.endsWith('/bookings')) posts++;
    });
    server.use(
      http.get(api('/me'), () => {
        ensureMockCsrfCookie(); // GET /me re-issues the cookie (#27)
        return undefined;
      }),
    );
    const { user } = renderApp('/book');
    const dialog = await openFourPm(user);
    document.cookie = 'csrf_token=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/';
    const before = db.bookings.length;
    await user.click(within(dialog).getByRole('button', { name: 'Book my spot' }));
    expect(await screen.findByRole('heading', { name: "You're in!" })).toBeInTheDocument();
    expect(posts).toBe(2);
    expect(db.bookings.length).toBe(before + 1);
    server.events.removeAllListeners();
  });
});
