import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { resetDb } from '@/mocks/db';
import { server } from '@/mocks/node';
import { api } from '@/mocks/utils';
import { clearCsrfCookie, renderApp } from '@/test/app';
import { UNDO_SLOT_FULL_MESSAGE } from './useRosterActions';

/* Today (AD02) error paths through the whole app, at 2:20 PM IST (Court 1's 2 PM game is on). */
beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
afterEach(() => {
  server.resetHandlers();
  server.events.removeAllListeners();
});
afterAll(() => server.close());
beforeEach(() => {
  resetDb();
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: 1440 >= Number(/min-width:\s*(\d+)px/.exec(query)?.[1] ?? 0),
    media: query,
    onchange: null,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
    dispatchEvent: () => false,
  }));
});

async function openRoster() {
  const app = renderApp('/admin/today', { persona: 'reception_admin' });
  await app.user.click(
    await screen.findByRole('button', {
      name: /^Badminton Court 1, 2 PM \(now\): 3 of 4 players booked/,
    }),
  );
  const panel = screen.getByRole('region', { name: 'Badminton · Court 1' });
  const noShow = within(panel).getAllByRole('button', { name: /^No-show, / })[0];
  const name = noShow.getAttribute('aria-label')!.replace('No-show, ', '');
  return { ...app, panel, noShow, name };
}

const overrideError = (code: string, status = 400, action?: string) =>
  http.post(api('/admin/bookings/:id/override'), async ({ request }) => {
    const body = (await request.clone().json()) as { action: string };
    if (action && body.action !== action) return undefined;
    return HttpResponse.json({ error_code: code, message: 'raw server text' }, { status });
  });

describe('Today — refusals in plain words', () => {
  it('NO_SHOW_TOO_EARLY names the real time it becomes possible', async () => {
    server.use(overrideError('NO_SHOW_TOO_EARLY'));
    const { user, noShow } = await openRoster();
    await user.click(noShow);
    expect(
      await screen.findByText('You can mark a no-show from 2:10 PM, 10 minutes after the start.'),
    ).toBeVisible();
    expect(screen.queryByText('raw server text')).not.toBeInTheDocument();
  });

  it('undoing a no-show after the spot was re-booked says so', async () => {
    server.use(overrideError('SLOT_FULL', 409, 'UNDO_NO_SHOW'));
    const { user, noShow, name } = await openRoster();
    await user.click(noShow);
    expect(await screen.findByText(`${name} marked as no-show`)).toBeVisible();
    await user.click(screen.getByRole('button', { name: 'Undo' }));
    expect(await screen.findByText(UNDO_SLOT_FULL_MESSAGE)).toBeVisible();
  });

  it('a race lost to the student (INVALID_OVERRIDE) tells staff to refresh', async () => {
    server.use(overrideError('INVALID_OVERRIDE'));
    const { user, noShow } = await openRoster();
    await user.click(noShow);
    expect(
      await screen.findByText(
        'This booking has already changed — the student or another staff member may have just acted. Refresh to see the latest.',
      ),
    ).toBeVisible();
  });

  it('a missing CSRF cookie is refused by the server and explained, nothing changes', async () => {
    const { user, noShow, panel } = await openRoster();
    clearCsrfCookie();
    await user.click(noShow);
    expect(
      await screen.findByText('Your session needs a refresh. Reload the page and try again.'),
    ).toBeVisible();
    expect(within(panel).getByText('3 of 4 players booked')).toBeInTheDocument();
  });

  it('a double-click on No-show sends one request', async () => {
    const posts: Request[] = [];
    server.events.on('request:start', ({ request }) => {
      if (request.method === 'POST' && request.url.includes('/override')) posts.push(request);
    });
    const { user, noShow, name } = await openRoster();
    await user.dblClick(noShow);
    expect(await screen.findByText(`${name} marked as no-show`)).toBeVisible();
    await waitFor(() => expect(posts).toHaveLength(1));
    expect(posts[0].headers.get('X-CSRF-Token')).toBe('mock-csrf-token');
  });
});
