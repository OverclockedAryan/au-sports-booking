import { focusManager } from '@tanstack/react-query';
import { act, configure, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { queryKeys } from '@/lib/api';
import type { Quota, SlotGrid } from '@/lib/api/types';
import { addDays } from '@/lib/time';
import { mockToday } from '@/mocks/clock';
import { db, resetDb } from '@/mocks/db';
import { server } from '@/mocks/node';
import { buildQuota, buildSlotGrid } from '@/mocks/rules';
import { api, apiError, ensureMockCsrfCookie } from '@/mocks/utils';
import { createTestQueryClient, makeMe, makeSession, renderRoutes } from '@/test/utils';
import BookPage from './BookPage';
import { formatLongDay } from './bookingUtils';

/*
 * Attacks on Book a court with the MSW mock backend (persona "Student – approved", mock clock
 * 2:20 PM IST; Badminton Court 1 at 4 PM has 3 spots left): double submit, rate limits, error
 * bodies that are not JSON, polling in a hidden tab and the grid rolling over at IST midnight.
 */
vi.setConfig({ testTimeout: 20_000 });
configure({ asyncUtilTimeout: 4_000 });
beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
afterEach(() => {
  server.resetHandlers();
  server.events.removeAllListeners();
  focusManager.setFocused(undefined);
});
afterAll(() => server.close());
beforeEach(() => {
  resetDb();
  ensureMockCsrfCookie();
});

const FOUR_PM = '4:00 PM, Court 1, 3 left, 1 of 4 spots booked';

function countRequests(method: string, suffix: string) {
  const seen = { count: 0 };
  server.events.on('request:start', ({ request }) => {
    if (request.method === method && new URL(request.url).pathname.endsWith(suffix))
      seen.count += 1;
  });
  return seen;
}

function renderBook() {
  const user = userEvent.setup();
  const queryClient = createTestQueryClient();
  const view = renderRoutes(
    [
      { path: '/book', element: <BookPage /> },
      { path: '/my-bookings', element: <p>My bookings page</p> },
    ],
    { initialPath: '/book', session: makeSession(makeMe()), queryClient },
  );
  return { user, queryClient, ...view };
}

async function openFourPm(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole('button', { name: FOUR_PM }));
  const dialog = await screen.findByRole('dialog', { name: 'Book your spot?' });
  return { dialog, book: within(dialog).getByRole('button', { name: 'Book my spot' }) };
}

const myConfirmed = () =>
  db.bookings.filter((b) => b.user_id === 'u-student-approved' && b.status === 'CONFIRMED').length;

describe('double submit', () => {
  it('a double click on "Book my spot" sends one POST /bookings and shows "You\'re in!"', async () => {
    const posts = countRequests('POST', '/bookings');
    const before = myConfirmed();
    const { user } = renderBook();
    const { book } = await openFourPm(user);
    await user.dblClick(book);
    expect(await screen.findByRole('heading', { name: "You're in!" })).toBeInTheDocument();
    expect(posts.count).toBe(1);
    expect(myConfirmed()).toBe(before + 1);
    expect(screen.queryByText('You already have a spot at this time.')).not.toBeInTheDocument();
  });

  it('Enter pressed twice on the focused button sends one POST /bookings', async () => {
    const posts = countRequests('POST', '/bookings');
    const { user } = renderBook();
    const { book } = await openFourPm(user);
    book.focus();
    await user.keyboard('{Enter}{Enter}');
    expect(await screen.findByRole('heading', { name: "You're in!" })).toBeInTheDocument();
    expect(posts.count).toBe(1);
  });

  it('clicks while the first request is still in flight are ignored', async () => {
    let release!: () => void;
    const gate = new Promise<void>((resolve) => (release = resolve));
    const posts = countRequests('POST', '/bookings');
    server.use(
      http.post(api('/bookings'), async () => {
        await gate;
        return undefined; // fall through to the mock backend
      }),
    );
    const { user } = renderBook();
    const { book } = await openFourPm(user);
    await user.click(book);
    await user.click(book);
    await user.click(book);
    release();
    expect(await screen.findByRole('heading', { name: "You're in!" })).toBeInTheDocument();
    expect(posts.count).toBe(1);
  });
});

describe('error bodies that are not JSON keep the student in the sheet to retry', () => {
  it.each([
    ['nginx 502 HTML', () => new HttpResponse('<html>502 Bad Gateway</html>', { status: 502 })],
    ['empty 500', () => new HttpResponse(null, { status: 500 })],
    ['truncated JSON 409', () => new HttpResponse('{"error_code": "SLOT_', { status: 409 })],
  ])('%s', async (_name, respond) => {
    server.use(http.post(api('/bookings'), respond));
    const { user } = renderBook();
    const { dialog, book } = await openFourPm(user);
    await user.click(book);
    expect(await within(dialog).findByText(/Something went wrong/)).toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: 'Book my spot' })).toBeEnabled();
    expect(screen.getByRole('dialog', { name: 'Book your spot?' })).toBeInTheDocument();
  });
});

describe('429 RATE_LIMITED', () => {
  it('keeps "Book my spot" disabled for Retry-After seconds, then lets the student retry', async () => {
    server.use(
      http.post(api('/bookings'), () =>
        HttpResponse.json(
          { error_code: 'RATE_LIMITED', message: 'Slow down.' },
          { status: 429, headers: { 'Retry-After': '2' } },
        ),
      ),
    );
    const { user } = renderBook();
    const { dialog, book } = await openFourPm(user);
    await user.click(book);
    expect(await within(dialog).findByText(/Too many tries/)).toBeInTheDocument();
    expect(within(dialog).getByRole('button', { name: 'Book my spot' })).toBeDisabled();
    server.resetHandlers();
    await waitFor(
      () => expect(within(dialog).getByRole('button', { name: 'Book my spot' })).toBeEnabled(),
      { timeout: 5_000 },
    );
  });
});

describe('polling (GET /slots every 15 s)', () => {
  it('stops while the tab is hidden and refetches when it is shown again', async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      const slots = countRequests('GET', '/slots');
      renderBook();
      await screen.findByRole('button', { name: FOUR_PM });
      const first = slots.count;
      await act(() => vi.advanceTimersByTimeAsync(15_500));
      await waitFor(() => expect(slots.count).toBe(first + 1));

      act(() => focusManager.setFocused(false));
      const hidden = slots.count;
      await act(() => vi.advanceTimersByTimeAsync(5 * 60_000));
      expect(slots.count).toBe(hidden);

      act(() => focusManager.setFocused(true));
      await waitFor(() => expect(slots.count).toBe(hidden + 1));
    } finally {
      vi.useRealTimers();
    }
  });
});

describe('IST midnight', () => {
  it('when a poll brings the next day, the quota card is refreshed for that day too', async () => {
    const today = mockToday();
    const tomorrow = addDays(today, 1);
    let day = today;
    const ananya = () => db.users.find((u) => u.id === 'u-student-approved')!;
    server.use(
      http.get(api('/slots'), ({ request }) => {
        const sportId = Number(new URL(request.url).searchParams.get('sport_id'));
        const grid = buildSlotGrid(ananya(), sportId, day) as SlotGrid;
        return HttpResponse.json({
          ...grid,
          server_time: day === today ? `${today}T23:59:50+05:30` : `${tomorrow}T00:00:05+05:30`,
        });
      }),
      http.get(api('/me/quota/today'), () => {
        const quota: Quota = buildQuota(ananya(), day);
        // Yesterday's badminton booking was used up; the new day starts fresh.
        if (day === today)
          quota.sports = quota.sports.map((s) => ({ ...s, used: s.limit, remaining: 0 }));
        return HttpResponse.json(quota);
      }),
    );
    const { queryClient } = renderBook();
    await screen.findByText(`Today · ${formatLongDay(today)}`);
    expect(await screen.findByText("You've used your 1 booking today")).toBeInTheDocument();

    day = tomorrow; // midnight passes; the next poll returns the new day
    await act(() => queryClient.refetchQueries({ queryKey: queryKeys.slots.all }));
    expect(await screen.findByText(`Today · ${formatLongDay(tomorrow)}`)).toBeInTheDocument();
    expect(await screen.findByText('You can book 1 more today')).toBeInTheDocument();
  });

  it('a grid that cannot load at all (a day now outside the window) offers Try again', async () => {
    server.use(http.get(api('/slots'), () => apiError(400, 'INVALID_WINDOW', 'x')));
    renderBook();
    expect(await screen.findByText("We couldn't load the times.")).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Try again' })).toBeInTheDocument();
  });
});

describe('the sport is closed while the page is open', () => {
  it('the next poll (404) drops it and shows another sport instead of a stale grid', async () => {
    const { queryClient } = renderBook();
    await screen.findByRole('button', { name: FOUR_PM });
    db.sports.find((s) => s.id === 1)!.is_active = false; // a Super admin closes Badminton
    await act(() => queryClient.refetchQueries({ queryKey: queryKeys.slots.all }));
    await waitFor(() =>
      expect(screen.queryByRole('button', { name: 'Badminton' })).not.toBeInTheDocument(),
    );
    expect(screen.queryByText(/Couldn't refresh/)).not.toBeInTheDocument();
    expect((await screen.findAllByRole('button', { name: /, Table 1, / })).length).toBeGreaterThan(
      0,
    );
  });
});

describe('double Undo', () => {
  it('a double click on Undo cancels once and never says it is too late', async () => {
    const cancels = countRequests('POST', '/cancel');
    const { user } = renderBook();
    const { book } = await openFourPm(user);
    await user.click(book);
    await screen.findByRole('heading', { name: "You're in!" });
    await user.dblClick(screen.getByRole('button', { name: 'Undo' }));
    expect(await screen.findByText('Booking undone. Your spot is free again.')).toBeInTheDocument();
    expect(cancels.count).toBe(1);
    expect(screen.queryByText("It's too late to cancel this booking yourself.")).toBeNull();
  });
});
