import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import { resetDb } from '@/mocks/db';
import { server } from '@/mocks/node';
import { setPersonaId, type PersonaId } from '@/mocks/personas';
import { api } from '@/mocks/utils';
import { renderApp } from '@/test/app';

/*
 * The whole app through the real router, guards, layouts and lazy pages, against the MSW mock
 * backend: where each kind of user lands, what each staff role can open, and what happens when
 * the session or the network goes away.
 */
beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
afterEach(() => server.resetHandlers());
afterAll(() => server.close());
beforeEach(() => resetDb());

const titleOf = (page: string) => `${page} · AU Sports Booking`;
async function expectPage(
  router: { state: { location: { pathname: string } } },
  path: string,
  title: string,
) {
  await waitFor(() => expect(router.state.location.pathname).toBe(path));
  await waitFor(() => expect(document.title).toBe(titleOf(title)));
}

describe('landing pages per user', () => {
  it.each<[PersonaId, string, string]>([
    ['signed_out', '/login', 'Sign in'],
    ['student_new', '/onboarding/details', 'Your details'],
    ['student_pending', '/pending', 'Waiting for approval'],
    ['student_rejected', '/rejected', 'Photos not accepted'],
    ['student_expired', '/reverify', 'Access ended'],
    ['student_approved', '/book', 'Book a court'],
    ['super_admin', '/admin', 'Home'],
    ['reception_admin', '/admin', 'Home'],
    ['view_only', '/admin', 'Home'],
  ])('%s opening / lands on %s', async (persona, path, title) => {
    const { router } = renderApp('/', { persona });
    await expectPage(router, path, title);
  });

  it('sends a signed-out visitor of a deep link to sign in, remembering where they were going', async () => {
    const { router } = renderApp('/book?sport=2', { persona: 'signed_out' });
    await expectPage(router, '/login', 'Sign in');
    expect(router.state.location.search).toBe(`?next=${encodeURIComponent('/book?sport=2')}`);
  });

  it('keeps students out of every staff page (sent to their own home, not a 403 page)', async () => {
    const { router } = renderApp('/admin/staff', { persona: 'student_approved' });
    await expectPage(router, '/book', 'Book a court');
    expect(screen.queryByText("You don't have access to this page")).not.toBeInTheDocument();
  });

  it('lets a waiting student look at /book (read-only, pages.md) and keeps an approved one off the onboarding steps', async () => {
    const pending = renderApp('/book', { persona: 'student_pending' });
    await expectPage(pending.router, '/book', 'Book a court');
    pending.unmount();
    const approved = renderApp('/onboarding/photos', { persona: 'student_approved' });
    await expectPage(approved.router, '/book', 'Book a court');
  });

  it('sends staff away from student pages to /admin', async () => {
    const { router } = renderApp('/my-bookings', { persona: 'reception_admin' });
    await expectPage(router, '/admin', 'Home');
  });

  it('shows a plain not-found page for an unknown path, with a way home', async () => {
    renderApp('/no/such/page', { persona: 'student_approved' });
    expect(await screen.findByText("We can't find that page")).toBeVisible();
    expect(screen.getByRole('link', { name: 'Go to home' })).toHaveAttribute('href', '/');
  });
});

describe('/login after signing in (open-redirect attempts)', () => {
  it.each([
    ['//evil.example/phish', '/book'],
    ['https://evil.example/', '/book'],
    ['javascript:alert(1)', '/book'],
    ['/my-bookings', '/my-bookings'],
  ])('?next=%s → %s', async (next, landing) => {
    const { router } = renderApp(`/login?next=${encodeURIComponent(next)}`, {
      persona: 'student_approved',
    });
    await waitFor(() => expect(router.state.location.pathname).toBe(landing));
  });
});

/** Staff pages a role may open (permissions.md §4/§6). Others show "no access" and are hidden. */
const STAFF_PAGES: Array<
  [string, string, Record<'super_admin' | 'reception_admin' | 'view_only', boolean>]
> = [
  ['/admin/today', 'Today', { super_admin: true, reception_admin: true, view_only: true }],
  [
    '/admin/verifications',
    'ID checks',
    { super_admin: true, reception_admin: true, view_only: false },
  ],
  [
    '/admin/blocks',
    'Block courts',
    // Decided (#72): Reception admins block courts too (#146, #147).
    { super_admin: true, reception_admin: true, view_only: false },
  ],
  [
    '/admin/venues',
    'Courts & spots',
    { super_admin: true, reception_admin: false, view_only: false },
  ],
  [
    '/admin/programs',
    'Programmes',
    { super_admin: true, reception_admin: false, view_only: false },
  ],
  [
    '/admin/staff',
    'Staff & roles',
    { super_admin: true, reception_admin: false, view_only: false },
  ],
  [
    '/admin/settings',
    'Booking rules',
    { super_admin: true, reception_admin: false, view_only: false },
  ],
  [
    '/admin/history',
    'History & export',
    { super_admin: true, reception_admin: true, view_only: true },
  ],
  ['/admin/audit', 'Activity log', { super_admin: true, reception_admin: false, view_only: false }],
  ['/admin/more', 'More', { super_admin: true, reception_admin: true, view_only: true }],
  ['/admin/help', 'Help & how-to', { super_admin: true, reception_admin: true, view_only: true }],
];

describe.each(['super_admin', 'reception_admin', 'view_only'] as const)(
  '%s on every staff page',
  (role) => {
    it.each(STAFF_PAGES)('%s (%s)', async (path, title, allowed) => {
      const { router } = renderApp(path, { persona: role });
      await expectPage(router, path, title);
      const noAccess = "You don't have access to this page";
      if (allowed[role]) {
        // The page itself rendered (its heading; no error boundary, no refusal).
        expect(await screen.findByRole('heading', { level: 1, name: title })).toBeInTheDocument();
        expect(screen.queryByText(noAccess)).not.toBeInTheDocument();
        expect(screen.queryByText('Something went wrong')).not.toBeInTheDocument();
      } else {
        expect(await screen.findByText(noAccess)).toBeInTheDocument();
        expect(screen.getByRole('link', { name: 'Go to Home' })).toHaveAttribute('href', '/admin');
        // …and the page is hidden from the staff navigation (not shown disabled).
        const nav = screen.getByRole('navigation', { name: 'Staff' });
        expect(within(nav).queryByRole('link', { name: new RegExp(`^${title}`) })).toBeNull();
      }
    });
  },
);

describe('session and network failures', () => {
  it('a 401 mid-session clears the session and lands on sign-in with a plain message', async () => {
    const { router, user } = renderApp('/book', { persona: 'student_approved' });
    await expectPage(router, '/book', 'Book a court');
    expect(await screen.findByRole('button', { name: 'Table tennis' })).toBeInTheDocument();

    // The session cookie expires on the server.
    setPersonaId('signed_out');
    await user.click(screen.getByRole('button', { name: 'Table tennis' }));

    await expectPage(router, '/login', 'Sign in');
    expect(await screen.findByText('Your session has ended. Please sign in again.')).toBeVisible();
  });

  it('shows a plain retryable error when GET /me fails with a 500, and recovers on retry', async () => {
    let fail = true;
    server.use(
      http.get(api('/me'), () =>
        fail
          ? HttpResponse.json(
              {
                error_code: 'SERVER_ERROR',
                message: 'Traceback (most recent call last)…',
                request_id: 'r1',
              },
              { status: 500 },
            )
          : undefined,
      ),
    );
    const { router, user } = renderApp('/book', { persona: 'student_approved' });
    // The plain sentence plus the request id to quote, never the server's own text.
    expect(
      await screen.findByText(/^Something went wrong on our side\. Please try again\./),
    ).toHaveTextContent('Reference: r1');
    expect(screen.queryByText(/Traceback/)).not.toBeInTheDocument();
    fail = false;
    await user.click(screen.getByRole('button', { name: 'Try again' }));
    await expectPage(router, '/book', 'Book a court');
  });

  it('says the server could not be reached when the network is down', async () => {
    server.use(http.get(api('/me'), () => HttpResponse.error()));
    renderApp('/book', { persona: 'student_approved' });
    expect(
      await screen.findByText("We couldn't reach the server. Check your connection and try again."),
    ).toBeVisible();
    expect(screen.getByRole('button', { name: 'Try again' })).toBeEnabled();
  });

  it('signing out clears the session and returns to /login', async () => {
    const { router, user } = renderApp('/admin/more', { persona: 'view_only' });
    const main = await screen.findByRole('main');
    await user.click(await within(main).findByRole('button', { name: 'Sign out' }));
    await expectPage(router, '/login', 'Sign in');
    // Going back to a staff page now asks for sign-in again.
    await router.navigate('/admin/today');
    await expectPage(router, '/login', 'Sign in');
  });
});
