import { act, configure, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient } from '@tanstack/react-query';
import { http, HttpResponse } from 'msw';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { queryKeys } from '@/lib/api';
import type { Me } from '@/lib/api/types';
import { mockToday } from '@/mocks/clock';
import { resetDb } from '@/mocks/db';
import { server } from '@/mocks/node';
import { setSimulateRace } from '@/mocks/personas';
import { api, apiError, ensureMockCsrfCookie } from '@/mocks/utils';
import { createTestQueryClient, makeMe, makeSession, renderRoutes } from '@/test/utils';
import BookPage from './BookPage';

/*
 * Runs against the real mock backend (MSW): persona "Student – approved" (Ananya), mock clock
 * 2:20 PM IST. Badminton Court 1 today: 2 PM 1 left · 3 PM Full · 4 PM 3 left · 6 PM Practice.
 */
// Multi-step flows against the mock backend; give them room when the whole suite runs in parallel.
vi.setConfig({ testTimeout: 20_000 });
configure({ asyncUtilTimeout: 4_000 });
beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
afterEach(() => server.resetHandlers());
afterAll(() => server.close());
beforeEach(() => {
  resetDb();
  ensureMockCsrfCookie();
});

function renderBook(path = '/book', me: Me = makeMe()) {
  const user = userEvent.setup();
  const queryClient = createTestQueryClient();
  const view = renderRoutes(
    [
      { path: '/book', element: <BookPage /> },
      { path: '/my-bookings', element: <p>My bookings page</p> },
    ],
    { initialPath: path, session: makeSession(me), queryClient },
  );
  return { user, queryClient, ...view };
}

const slotButton = (name: string) => screen.findByRole('button', { name });
const at = (hhmm: string) => encodeURIComponent(`${mockToday()}T${hhmm}:00+05:30`);

describe('BookPage — slot states (S05)', () => {
  it('shows every state in words, folds earlier times and writes the quota in plain words', async () => {
    const { user } = renderBook();

    expect(await slotButton('2:00 PM, Court 1, 1 left, last spot')).toBeEnabled();
    expect(
      screen.getByRole('button', { name: '3:00 PM, Court 1, Full, all 4 spots booked' }),
    ).toBeDisabled();
    expect(
      screen.getByRole('button', { name: '4:00 PM, Court 1, 3 left, 1 of 4 spots booked' }),
    ).toBeEnabled();
    expect(
      screen.getByRole('button', { name: '6:00 PM, Court 1, Practice, court closed' }),
    ).toBeDisabled();
    expect(screen.getByText('You can book 1 more today')).toBeInTheDocument();
    expect(
      screen.getByText('Each court fits 4 players. Tap a time to book 1 spot.'),
    ).toBeInTheDocument();
    expect(screen.getByText(/^Today · /)).toBeInTheDocument();

    // Past times are folded per court.
    expect(
      screen.queryByRole('button', { name: '8:00 AM, Court 1, Over' }),
    ).not.toBeInTheDocument();
    const court1 = screen.getByRole('region', { name: 'Court 1' });
    await user.click(within(court1).getByRole('button', { name: 'Show earlier times (6)' }));
    expect(screen.getByRole('button', { name: '8:00 AM, Court 1, Over' })).toBeDisabled();

    // Table tennis: Ananya already has 5 PM on Table 1, so the rest says "Limit reached".
    await user.click(screen.getByRole('button', { name: 'Table tennis' }));
    expect(await slotButton("5:00 PM, Table 1, You're in")).toBeEnabled();
    expect(
      screen.getByRole('button', {
        name: "4:00 PM, Table 2, Limit reached, you've used your bookings for today",
      }),
    ).toBeDisabled();
    expect(screen.getByText("You've used your 1 booking today")).toBeInTheDocument();
  });
});

describe('BookPage — booking (S06, S07)', () => {
  it('confirms with pre-computed times, shows "You\'re in!" and undoes within the grace window', async () => {
    const { user } = renderBook();
    await user.click(await slotButton('4:00 PM, Court 1, 3 left, 1 of 4 spots booked'));

    const dialog = await screen.findByRole('dialog', { name: 'Book your spot?' });
    expect(within(dialog).getByText('Badminton · Court 1')).toBeInTheDocument();
    expect(within(dialog).getByText('Today, 4:00 – 5:00 PM')).toBeInTheDocument();
    expect(within(dialog).getByText('1 of 4 booked')).toBeInTheDocument();
    expect(within(dialog).queryByText("You'll take the last spot.")).not.toBeInTheDocument();
    expect(
      within(dialog).getByText('Arrive by 4:10 PM, or staff may give your spot to someone else.'),
    ).toBeInTheDocument();
    expect(
      within(dialog).getByText('Changed your mind? Cancel free until 3:30 PM.'),
    ).toBeInTheDocument();
    expect(within(dialog).getByText('This uses your 1 booking today.')).toBeInTheDocument();

    await user.click(within(dialog).getByRole('button', { name: 'Book my spot' }));
    expect(await screen.findByRole('heading', { name: "You're in!" })).toHaveFocus();
    expect(screen.getByText('You + 1 other · 2 spots left')).toBeInTheDocument();
    expect(screen.getByText('Booked. Undo within 3 min')).toBeInTheDocument();

    // Invite friends: no Web Share API in jsdom, so the link is copied.
    await user.click(screen.getByRole('button', { name: 'Invite friends' }));
    expect(await screen.findByText('Link copied')).toBeInTheDocument();
    const copied = await navigator.clipboard.readText();
    expect(copied).toContain('/book?sport=1&venue=1&start=');
    expect(decodeURIComponent(copied)).toContain(`${mockToday()}T16:00:00+05:30`);

    await user.click(screen.getByRole('button', { name: 'Undo' }));
    expect(await screen.findByText('Booking undone. Your spot is free again.')).toBeInTheDocument();
    expect(await slotButton('4:00 PM, Court 1, 3 left, 1 of 4 spots booked')).toBeEnabled();
  });

  it('hides Undo when self-cancellation is turned off', async () => {
    const me = makeMe();
    const { user } = renderBook('/book', {
      ...me,
      settings: { ...me.settings, enable_self_cancellation: false },
    });
    await user.click(await slotButton('4:00 PM, Court 1, 3 left, 1 of 4 spots booked'));
    const dialog = await screen.findByRole('dialog', { name: 'Book your spot?' });
    expect(within(dialog).getByText(/Cancelling is turned off/)).toBeInTheDocument();
    await user.click(within(dialog).getByRole('button', { name: 'Book my spot' }));
    expect(await screen.findByRole('heading', { name: "You're in!" })).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Undo' })).not.toBeInTheDocument();
  });
});

describe('BookPage — someone took the last spot (S08)', () => {
  it('shows "Sorry, that spot just went", refetches the grid and stays on the page', async () => {
    setSimulateRace(true);
    const slotRequests = vi.fn();
    server.events.on('request:start', ({ request }) => {
      if (new URL(request.url).pathname.endsWith('/slots')) slotRequests();
    });
    const { user } = renderBook();

    await user.click(await slotButton('2:00 PM, Court 1, 1 left, last spot'));
    const dialog = await screen.findByRole('dialog', { name: 'Book your spot?' });
    expect(within(dialog).getByText("You'll take the last spot.")).toBeInTheDocument();
    const before = slotRequests.mock.calls.length;
    await user.click(within(dialog).getByRole('button', { name: 'Book my spot' }));

    expect(await screen.findByText('Sorry, that spot just went.')).toBeInTheDocument();
    expect(screen.getByText(/Someone booked the last 2:00 PM spot on Court 1/)).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    expect(await slotButton('2:00 PM, Court 1, Full, all 4 spots booked')).toBeDisabled();
    expect(slotRequests.mock.calls.length).toBeGreaterThan(before);
    expect(screen.getByRole('heading', { name: 'Book a court' })).toBeInTheDocument();
    server.events.removeAllListeners();
  });
});

describe('BookPage — other booking errors keep the student on the grid', () => {
  async function bookFourPm(code: string, status: number, details?: unknown) {
    server.use(http.post(api('/bookings'), () => apiError(status, code, 'x', details)));
    const view = renderBook();
    await view.user.click(await slotButton('4:00 PM, Court 1, 3 left, 1 of 4 spots booked'));
    const dialog = await screen.findByRole('dialog', { name: 'Book your spot?' });
    await view.user.click(within(dialog).getByRole('button', { name: 'Book my spot' }));
    await waitFor(() => expect(screen.queryByRole('dialog')).not.toBeInTheDocument());
    expect(screen.getByRole('heading', { name: 'Book a court' })).toBeInTheDocument();
    return view;
  }

  it('ALREADY_BOOKED_THIS_SLOT offers My bookings', async () => {
    await bookFourPm('ALREADY_BOOKED_THIS_SLOT', 409);
    expect(screen.getByText('You already have a spot at this time.')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'See my bookings' })).toHaveAttribute(
      'href',
      '/my-bookings',
    );
  });

  it('QUOTA_EXCEEDED says the day is used up', async () => {
    await bookFourPm('QUOTA_EXCEEDED', 409);
    expect(screen.getByText("You've used all your bookings for today.")).toBeInTheDocument();
  });

  it('SLOT_UNAVAILABLE adds the block reason', async () => {
    await bookFourPm('SLOT_UNAVAILABLE', 409, { block_reason: 'Net repair' });
    expect(screen.getByText('This time is closed now.')).toBeInTheDocument();
    expect(screen.getByText(/“Net repair”/)).toBeInTheDocument();
  });

  it('INVALID_WINDOW says the time can no longer be booked', async () => {
    await bookFourPm('INVALID_WINDOW', 400);
    expect(screen.getByText('That time can no longer be booked.')).toBeInTheDocument();
  });

  it('ACCOUNT_UNVERIFIED refetches /me so the guard can move the student', async () => {
    const invalidate = vi.spyOn(QueryClient.prototype, 'invalidateQueries');
    await bookFourPm('ACCOUNT_UNVERIFIED', 403);
    expect(invalidate).toHaveBeenCalledWith({ queryKey: queryKeys.me });
    invalidate.mockRestore();
  });
});

describe('BookPage — states', () => {
  it('keeps the grid and offers Try again when a poll fails', async () => {
    const { user, queryClient } = renderBook();
    await slotButton('2:00 PM, Court 1, 1 left, last spot');
    server.use(http.get(api('/slots'), () => apiError(500, 'SERVER_ERROR', 'x')));
    await act(() => queryClient.refetchQueries({ queryKey: queryKeys.slots.all }));

    expect(
      await screen.findByText(/Couldn't refresh — showing times from 2:20 PM/),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('button', { name: '2:00 PM, Court 1, 1 left, last spot' }),
    ).toBeEnabled();
    server.resetHandlers();
    await user.click(screen.getByRole('button', { name: 'Try again' }));
    await waitFor(() => expect(screen.queryByText(/Couldn't refresh/)).not.toBeInTheDocument());
  });

  it('shows a read-only grid and a status banner for a student who is not approved', async () => {
    renderBook('/book', makeMe({ verification_status: 'PENDING' }));
    const slot = await slotButton('4:00 PM, Court 1, 3 left, 1 of 4 spots booked');
    expect(slot).toBeDisabled();
    expect(screen.getByRole('link', { name: 'See my status' })).toHaveAttribute('href', '/pending');
  });

  it('says no courts are open when there are none', async () => {
    server.use(http.get(api('/sports'), () => HttpResponse.json([])));
    renderBook();
    expect(await screen.findByText('No courts are open for booking today.')).toBeInTheDocument();
  });
});

describe('BookPage — Invite friends deep link', () => {
  it('selects the sport, highlights and focuses the slot, and never books by itself', async () => {
    // A raw "+" in the offset (as pasted from a chat app) still works.
    renderBook(`/book?sport=1&venue=4&start=${mockToday()}T17:00:00+05:30`);

    const linked = await screen.findByRole('button', { name: /^5:00 PM, Court 4, 1 left/ });
    await waitFor(() => expect(linked).toHaveFocus());
    expect(linked.closest('[data-highlighted]')).not.toBeNull();
    expect(linked).toHaveAccessibleDescription("Your friend's game");
    expect(linked).toHaveAttribute('data-state', 'last');
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('says so when the linked time is not in the grid', async () => {
    renderBook(`/book?sport=1&venue=4&start=${at('03:00')}`);
    expect(
      await screen.findByText("That time isn't available any more — here are today's times."),
    ).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
  });

  it('explains why a linked slot cannot be booked (closed by the office)', async () => {
    renderBook(`/book?sport=1&venue=1&start=${at('18:00')}`);
    expect(await screen.findByText('This time is closed now.')).toBeInTheDocument();
    expect(
      screen.getByText(
        'The sports office closed Court 1 at 6:00 PM for “Practice”. Pick another time below.',
      ),
    ).toBeInTheDocument();
    expect(screen.queryByRole('dialog')).not.toBeInTheDocument();
    const linked = screen.getByRole('button', { name: '6:00 PM, Court 1, Practice, court closed' });
    expect(linked.closest('[data-highlighted]')).not.toBeNull();
  });

  it('switches to the linked sport and says when you are already in', async () => {
    renderBook(`/book?sport=2&venue=5&start=${at('17:00')}`);
    expect(await screen.findByText("You're already in this game")).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Table tennis' })).toHaveAttribute(
      'aria-pressed',
      'true',
    );
    expect(screen.getByRole('link', { name: 'See my bookings' })).toHaveAttribute(
      'href',
      '/my-bookings',
    );
  });

  it('unfolds earlier times for a game that is over', async () => {
    renderBook(`/book?sport=1&venue=3&start=${at('10:00')}`);
    expect(
      await screen.findByText("That time isn't available any more — here are today's times."),
    ).toBeInTheDocument();
    const linked = screen.getByRole('button', { name: '10:00 AM, Court 3, Over' });
    expect(linked.closest('[data-highlighted]')).not.toBeNull();
  });
});

describe('BookPage — desktop (SD01)', () => {
  it('shows the courts × times board and the right rail', async () => {
    vi.stubGlobal(
      'matchMedia',
      (query: string) =>
        ({
          matches: query.includes('min-width: 1024px'),
          media: query,
          addEventListener: () => {},
          removeEventListener: () => {},
        }) as unknown as MediaQueryList,
    );
    const { user } = renderBook();

    const board = await screen.findByRole('table', { name: /Badminton: courts and times/ });
    expect(within(board).getByRole('rowheader', { name: /Court 1/ })).toBeInTheDocument();
    expect(
      within(board).getByRole('button', { name: '2:00 PM, Court 1, 1 left, last spot' }),
    ).toBeEnabled();
    expect(within(board).queryByRole('columnheader', { name: '8:00 AM' })).not.toBeInTheDocument();
    await user.click(within(board).getByRole('button', { name: /Earlier/ }));
    expect(within(board).getByRole('columnheader', { name: '8:00 AM' })).toBeInTheDocument();

    const rail = screen.getByRole('complementary', { name: 'Your day and the rules' });
    expect(await within(rail).findByText('5:00 – 6:00 PM · Table 1')).toBeInTheDocument();
    expect(within(rail).getByRole('button', { name: 'Cancel' })).toBeInTheDocument();
    expect(within(rail).getByText('What the times mean')).toBeInTheDocument();
    expect(within(rail).getByText('Up to 1 booking a day')).toBeInTheDocument();
    expect(within(rail).getByText('Cancel free up to 30 min before the start')).toBeInTheDocument();
    expect(
      within(rail).getByText("Booked by mistake? Undo within 3 min, even once it's started"),
    ).toBeInTheDocument();
    expect(within(rail).getByText('Arrive within 10 min of the start')).toBeInTheDocument();
  });

  it('explains whole courts in the key unless the board has a shared court (#152)', async () => {
    vi.stubGlobal(
      'matchMedia',
      (query: string) =>
        ({
          matches: query.includes('min-width: 1024px'),
          media: query,
          addEventListener: () => {},
          removeEventListener: () => {},
        }) as unknown as MediaQueryList,
    );
    const { user } = renderBook();
    await screen.findByRole('table', { name: /Badminton: courts and times/ });
    const key = screen.getByRole('region', { name: 'What the times mean' });
    // The sample Badminton courts have 4 spots each, so the key explains shared spots.
    expect(within(key).getByText('Last spot: Only 1 spot is left.')).toBeInTheDocument();
    expect(within(key).queryByText(/^Available:/)).not.toBeInTheDocument();

    // Tennis is a whole court, like every real court (#61).
    await user.click(screen.getByRole('button', { name: 'Tennis' }));
    await screen.findByRole('table', { name: /Tennis: courts and times/ });
    expect(
      await within(key).findByText('Available: Nobody has booked the court yet.'),
    ).toBeInTheDocument();
    expect(within(key).getByText('Booked: Someone has booked the court.')).toBeInTheDocument();
    expect(within(key).queryByText(/Last spot|left:/)).not.toBeInTheDocument();
  });
});
