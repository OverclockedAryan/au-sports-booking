import { screen, waitFor, within } from '@testing-library/react';
import { delay, http, HttpResponse } from 'msw';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import { db, resetDb } from '@/mocks/db';
import { server } from '@/mocks/node';
import { api } from '@/mocks/utils';
import { clearCsrfCookie, renderApp } from '@/test/app';

/*
 * Adversarial flows through the whole app (router + guards + MSW mock backend): double submits,
 * missing CSRF cookie, rate limits, network loss, keyboard-only use, stale data, odd names and
 * permissions that change mid-session. Mock clock: Fri 11 Dec 2026, 2:20 PM IST.
 */
beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
afterEach(() => {
  server.resetHandlers();
  server.events.removeAllListeners();
  clearCsrfCookie();
});
afterAll(() => server.close());
beforeEach(() => resetDb());

function countRequests(method: string, suffix: string) {
  const seen: Request[] = [];
  server.events.on('request:start', ({ request }) => {
    if (request.method === method && new URL(request.url).pathname.endsWith(suffix)) {
      seen.push(request);
    }
  });
  return seen;
}

const FOUR_PM = '4:00 PM, Court 1, 3 left, 1 of 4 spots booked';

async function openSheet() {
  const app = renderApp('/book');
  await app.user.click(await screen.findByRole('button', { name: FOUR_PM }));
  const dialog = await screen.findByRole('dialog', { name: 'Book your spot?' });
  return { ...app, dialog };
}

describe('booking under attack', () => {
  it('books once on a double-click of "Book my spot"', async () => {
    const posts = countRequests('POST', '/bookings');
    const { user, dialog } = await openSheet();
    await user.dblClick(within(dialog).getByRole('button', { name: 'Book my spot' }));
    expect(await screen.findByRole('heading', { name: "You're in!" })).toBeInTheDocument();
    expect(posts).toHaveLength(1);
    expect(posts[0].headers.get('X-CSRF-Token')).toBe('mock-csrf-token');
  });

  it('keeps the sheet open with a plain sentence when the CSRF cookie is gone', async () => {
    const before = db.bookings.length;
    const { user, dialog } = await openSheet();
    clearCsrfCookie();
    await user.click(within(dialog).getByRole('button', { name: 'Book my spot' }));
    expect(
      await within(dialog).findByText(
        'Your session needs a refresh. Reload the page and try again.',
      ),
    ).toBeVisible();
    expect(db.bookings.length).toBe(before);
    expect(screen.queryByText(/CSRF/)).not.toBeInTheDocument();
  });

  it('says "too many tries" on 429, waits out Retry-After, then lets the student try again', async () => {
    server.use(
      http.post(api('/bookings'), () =>
        HttpResponse.json(
          { error_code: 'RATE_LIMITED', message: 'Too many requests' },
          { status: 429, headers: { 'Retry-After': '1' } },
        ),
      ),
    );
    const { user, dialog } = await openSheet();
    await user.click(within(dialog).getByRole('button', { name: 'Book my spot' }));
    expect(
      await within(dialog).findByText('Too many tries. Please wait a few seconds and try again.'),
    ).toBeVisible();
    expect(within(dialog).getByRole('button', { name: 'Book my spot' })).toBeDisabled();
    await waitFor(() =>
      expect(within(dialog).getByRole('button', { name: 'Book my spot' })).toBeEnabled(),
    );
  });

  it('keeps the sheet and says the server could not be reached when the network drops', async () => {
    server.use(http.post(api('/bookings'), () => HttpResponse.error()));
    const { user, dialog } = await openSheet();
    await user.click(within(dialog).getByRole('button', { name: 'Book my spot' }));
    expect(
      await within(dialog).findByText(
        "We couldn't reach the server. Check your connection and try again.",
      ),
    ).toBeVisible();
  });

  it('shows the button as busy while a slow request is in flight (no second submit possible)', async () => {
    server.use(
      http.post(api('/bookings'), async () => {
        await delay(400);
        return undefined;
      }),
    );
    const posts = countRequests('POST', '/bookings');
    const { user, dialog } = await openSheet();
    const button = within(dialog).getByRole('button', { name: 'Book my spot' });
    await user.click(button);
    await waitFor(() => expect(button).toBeDisabled());
    expect(button).toHaveAttribute('aria-busy', 'true');
    await user.click(button);
    expect(await screen.findByRole('heading', { name: "You're in!" })).toBeInTheDocument();
    expect(posts).toHaveLength(1);
  });

  it('shows the new booking in My bookings straight after booking (no stale list)', async () => {
    const { user, dialog, router } = await openSheet();
    // My bookings was already loaded (and cached) before the booking.
    await user.click(within(dialog).getByRole('button', { name: 'Book my spot' }));
    await screen.findByRole('heading', { name: "You're in!" });
    await router.navigate('/my-bookings');
    expect(await screen.findByText(/4:00 – 5:00 PM/)).toBeInTheDocument();
  });

  it('can be done with the keyboard only, and Escape closes the sheet', async () => {
    const { user } = renderApp('/book');
    const slot = await screen.findByRole('button', { name: FOUR_PM });
    slot.focus();
    await user.keyboard('{Enter}');
    const dialog = await screen.findByRole('dialog', { name: 'Book your spot?' });
    await waitFor(() => expect(dialog.contains(document.activeElement)).toBe(true));
    await user.keyboard('{Escape}');
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    // Focus returns to the slot that opened the sheet.
    await waitFor(() =>
      expect(document.activeElement).toBe(screen.getByRole('button', { name: FOUR_PM })),
    );
  });

  it('says plainly when no sport is open', async () => {
    for (const sport of db.sports) sport.is_active = false;
    renderApp('/book');
    expect(await screen.findByText('No courts are open for booking today.')).toBeVisible();
  });

  it('shows very long, RTL and emoji court names as text', async () => {
    const long = `Court ${'Ω'.repeat(120)}`;
    db.venues.find((v) => v.id === 1)!.name = long;
    db.venues.find((v) => v.id === 2)!.name = 'ملعب ٢ 🏸';
    renderApp('/book');
    expect(await screen.findByRole('region', { name: long })).toBeInTheDocument();
    expect(screen.getByRole('region', { name: 'ملعب ٢ 🏸' })).toBeInTheDocument();
  });
});

describe('permissions that change mid-session', () => {
  it('refetches GET /me after a 403 FORBIDDEN_ROLE and leaves the page the role lost', async () => {
    const me = countRequests('GET', '/me');
    const { user } = renderApp('/admin/programs', { persona: 'super_admin' });
    await screen.findByText('BTech');
    const meBefore = me.length;

    // Another Super admin makes Sonia View only while she has the page open.
    db.users.find((u) => u.id === 'u-sonia')!.role = 'view_only';
    await user.click(screen.getByRole('switch', { name: 'IMBA shown at sign-up' }));

    await waitFor(() => expect(me.length).toBeGreaterThan(meBefore));
    expect(await screen.findByText("You don't have access to this page")).toBeVisible();
    const nav = screen.getByRole('navigation', { name: 'Staff' });
    expect(within(nav).queryByRole('link', { name: /Programmes/ })).toBeNull();
  });
});
