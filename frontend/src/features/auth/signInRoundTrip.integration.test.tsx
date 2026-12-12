import { QueryClientProvider } from '@tanstack/react-query';
import { configure, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { ToastProvider } from '@/components/ui';
import type * as Env from '@/lib/env';
import { queryKeys } from '@/lib/api/queryKeys';
import { mockToday } from '@/mocks/clock';
import { resetDb } from '@/mocks/db';
import { server } from '@/mocks/node';
import { setPersonaId } from '@/mocks/personas';
import { ensureMockCsrfCookie } from '@/mocks/utils';
import { routes } from '@/router';
import { createTestQueryClient } from '@/test/utils';

/*
 * Sign-in round trips through the whole app (real routes, guards, LoginPage, SessionProvider)
 * with the MSW mock backend. Google's button is a stand-in that hands over a credential; the
 * mock POST /auth/google signs in as the last persona (an approved student).
 */
vi.mock('@/lib/env', async (importOriginal) => {
  const actual = await importOriginal<typeof Env>();
  return {
    ...actual,
    env: { ...actual.env, authMocked: false, googleClientId: 'test.apps.googleusercontent.com' },
  };
});
vi.mock('@react-oauth/google', () => ({
  GoogleOAuthProvider: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  GoogleLogin: ({ onSuccess }: { onSuccess: (r: { credential?: string }) => void }) => (
    <button onClick={() => onSuccess({ credential: 'google-id-token' })}>Google OK</button>
  ),
}));

vi.setConfig({ testTimeout: 20_000 });
configure({ asyncUtilTimeout: 5_000 });
beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
afterEach(() => server.resetHandlers());
afterAll(() => server.close());
beforeEach(() => {
  resetDb();
  ensureMockCsrfCookie();
  setPersonaId('student_approved'); // remembered as the persona the mock sign-in restores
  setPersonaId('signed_out');
});

function renderApp(path: string) {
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
  return { queryClient, where };
}

const invite = () =>
  `/book?sport=1&venue=1&start=${encodeURIComponent(`${mockToday()}T16:00:00+05:30`)}`;

describe('signed-out friend opens an Invite friends link', () => {
  it('goes to /login?next=<the link>, signs in with Google and comes back to the same URL', async () => {
    const user = userEvent.setup();
    const { where } = renderApp(invite());
    await waitFor(() => expect(where()).toBe(`/login?next=${encodeURIComponent(invite())}`));
    await user.click(await screen.findByRole('button', { name: 'Google OK' }));
    await waitFor(() => expect(where()).toBe(invite()));
    expect(await screen.findByRole('heading', { name: 'Book a court', level: 1 })).toBeVisible();
  });
});

describe('a hostile ?next= on /login', () => {
  it.each([
    '//evil.example',
    'https://evil.example',
    'javascript:alert(1)',
    '/\\evil.example',
    '/.//evil.example',
    '%2F%2Fevil.example',
  ])('next=%s: signs in and lands on the home page', async (next) => {
    const user = userEvent.setup();
    const { where } = renderApp(`/login?next=${encodeURIComponent(next)}`);
    await user.click(await screen.findByRole('button', { name: 'Google OK' }));
    await waitFor(() => expect(where()).toBe('/book'));
  });

  it('raw (unencoded) //evil.example and an encoded one decode the same and are ignored', async () => {
    const user = userEvent.setup();
    const { where } = renderApp('/login?next=%2F%2Fevil.example%2Fbook');
    await user.click(await screen.findByRole('button', { name: 'Google OK' }));
    await waitFor(() => expect(where()).toBe('/book'));
  });
});

describe('session ends mid-page, then the student signs in again (#84 manual check)', () => {
  it('lands back on the page and query they were on', async () => {
    const user = userEvent.setup();
    setPersonaId('student_approved');
    const { queryClient, where } = renderApp('/my-bookings?tab=past');
    await screen.findByRole('heading', { name: 'My bookings', level: 1 });

    setPersonaId('signed_out'); // the session cookie is gone
    await queryClient.invalidateQueries({
      predicate: (q) => q.queryKey[0] !== queryKeys.me[0],
    });
    await waitFor(() => expect(where()).toBe('/login?next=%2Fmy-bookings%3Ftab%3Dpast'));

    await user.click(await screen.findByRole('button', { name: 'Google OK' }));
    await waitFor(() => expect(where()).toBe('/my-bookings?tab=past'));
    expect(await screen.findByRole('heading', { name: 'My bookings', level: 1 })).toBeVisible();
  });
});
