import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import type { Booking, Me, MyBookings } from '@/lib/api/types';
import { addMinutes } from '@/lib/time';
import { mockNow } from '@/mocks/clock';
import { resetDb } from '@/mocks/db';
import { server } from '@/mocks/node';
import { api, ensureMockCsrfCookie } from '@/mocks/utils';
import { createTestQueryClient, makeMe, makeSession, renderRoutes } from '@/test/utils';
import MyBookingsPage from './MyBookingsPage';

/* Real mock backend: Ananya has Table tennis · Table 1 at 5 PM today (clock 2:20 PM). */
beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
afterEach(() => server.resetHandlers());
afterAll(() => server.close());
beforeEach(() => {
  resetDb();
  ensureMockCsrfCookie();
});

function renderPage(me: Me = makeMe()) {
  const user = userEvent.setup();
  renderRoutes(
    [
      { path: '/my-bookings', element: <MyBookingsPage /> },
      { path: '/book', element: <p>Book page</p> },
    ],
    { initialPath: '/my-bookings', session: makeSession(me), queryClient: createTestQueryClient() },
  );
  return { user };
}

function fakeBooking(overrides: Partial<Booking>): Booking {
  const start = addMinutes(mockNow(), 20).toISOString();
  return {
    id: 'b-x',
    user_id: 'u-student-approved',
    venue_id: 1,
    sport_id: 1,
    booking_date: '2026-12-11',
    start_time: start,
    end_time: addMinutes(start, 60).toISOString(),
    status: 'CONFIRMED',
    spot_no: 1,
    cancellation_reason: null,
    no_show_at: null,
    created_at: addMinutes(mockNow(), -120).toISOString(),
    booked_count: 2,
    capacity: 4,
    venue_name: 'Court 1',
    sport_name: 'Badminton',
    cancel_until: null,
    undo_until: null,
    ...overrides,
  };
}

describe('MyBookingsPage — Upcoming (S09)', () => {
  it('lists the booking with counts only, the free-cancel time and the office cancellation', async () => {
    renderPage();
    const list = await screen.findByRole('list', { name: 'Upcoming bookings' });
    expect(screen.getByText('Upcoming (1)')).toBeInTheDocument();
    expect(within(list).getByText('Today, 5:00 – 6:00 PM')).toBeInTheDocument();
    expect(within(list).getByText('Booked')).toBeInTheDocument();
    expect(within(list).getByText('Table tennis · Table 1')).toBeInTheDocument();
    expect(within(list).getByText('Just you so far')).toBeInTheDocument();
    expect(within(list).getByText('Free cancellation until 4:30 PM')).toBeInTheDocument();
    expect(within(list).getByRole('button', { name: 'Invite friends' })).toBeInTheDocument();
    expect(within(list).getByRole('button', { name: 'Cancel spot' })).toBeInTheDocument();

    // Yesterday's game cancelled by the office, with the reason quoted.
    expect(within(list).getByText('Cancelled by office')).toBeInTheDocument();
    expect(
      within(list).getByText(/“Court closed for inter-college practice. Sorry!”/),
    ).toBeInTheDocument();
    expect(within(list).getByRole('link', { name: 'Book another time' })).toHaveAttribute(
      'href',
      '/book?sport=1',
    );
  });

  it('hides Cancel and explains once the cancellation cutoff has passed', async () => {
    server.use(
      http.get(api('/me/bookings'), () =>
        HttpResponse.json<MyBookings>({
          upcoming: [fakeBooking({})],
          past: [],
          server_time: mockNow().toISOString(),
        }),
      ),
    );
    renderPage();
    expect(await screen.findByText(/^Free cancellation ended at/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Cancel spot' })).not.toBeInTheDocument();
  });

  it('with a cutoff of 0 says "any time before it starts"', async () => {
    const me = makeMe();
    renderPage({ ...me, settings: { ...me.settings, self_cancel_cutoff_mins: 0 } });
    expect(
      await screen.findByText('Free cancellation any time before it starts at 5:00 PM'),
    ).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Cancel spot' })).toBeInTheDocument();
  });

  it('explains plainly when the sports office changed the booking first', async () => {
    const { user } = renderPage();
    await user.click(await screen.findByRole('button', { name: 'Cancel spot' }));
    const sheet = await screen.findByRole('alertdialog');
    server.use(
      http.post(api('/bookings/:id/cancel'), () =>
        HttpResponse.json(
          { error_code: 'CANCELLATION_WINDOW_CLOSED', message: 'Too late.' },
          { status: 400 },
        ),
      ),
    );
    await user.click(within(sheet).getByRole('button', { name: 'Yes, cancel my spot' }));
    expect(
      await screen.findByText("It's too late to cancel this booking yourself."),
    ).toBeInTheDocument();
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
  });

  it('Invite friends shares the day of a booking made ahead, not just the time', async () => {
    // Clock: Fri 11 Dec, 2:20 PM. The booking is tomorrow morning.
    server.use(
      http.get(api('/me/bookings'), () =>
        HttpResponse.json<MyBookings>({
          upcoming: [
            fakeBooking({
              booking_date: '2026-12-12',
              start_time: '2026-12-12T09:00:00+05:30',
              end_time: '2026-12-12T10:00:00+05:30',
            }),
          ],
          past: [],
          server_time: mockNow().toISOString(),
        }),
      ),
    );
    const share = vi.fn().mockResolvedValue(undefined);
    Object.defineProperty(navigator, 'share', { value: share, configurable: true });
    try {
      const { user } = renderPage();
      await user.click(await screen.findByRole('button', { name: 'Invite friends' }));
      expect(share).toHaveBeenCalledTimes(1);
      const [data] = share.mock.calls[0] as [ShareData];
      expect(data.title).toBe('Badminton · Court 1');
      expect(data.text).toBe(
        'I booked Badminton · Court 1 for Sat 12 Dec at 9:00 AM. Book your own spot:',
      );
      expect(new URL(data.url ?? '').searchParams.get('start')).toBe('2026-12-12T09:00:00+05:30');
    } finally {
      Reflect.deleteProperty(navigator, 'share');
    }
  });

  it('hides Cancel when self-cancellation is turned off', async () => {
    const me = makeMe();
    renderPage({ ...me, settings: { ...me.settings, enable_self_cancellation: false } });
    expect(await screen.findByText(/Cancelling yourself is turned off/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Cancel spot' })).not.toBeInTheDocument();
  });
});

describe('MyBookingsPage — cancel your spot (S10)', () => {
  it('asks first, cancels, confirms with a toast and updates the list', async () => {
    const { user } = renderPage();
    await user.click(await screen.findByRole('button', { name: 'Cancel spot' }));

    const sheet = await screen.findByRole('alertdialog', { name: 'Cancel your 5:00 PM spot?' });
    expect(within(sheet).getByText('Your spot goes back to other students.')).toBeInTheDocument();
    expect(
      await within(sheet).findByText('You get the booking back — 1 left today.'),
    ).toBeInTheDocument();
    // The safe choice has focus first.
    expect(within(sheet).getByRole('button', { name: 'Keep my spot' })).toHaveFocus();

    await user.click(within(sheet).getByRole('button', { name: 'Yes, cancel my spot' }));
    expect(await screen.findByText('Your 5:00 PM spot is cancelled.')).toBeInTheDocument();
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
    expect(await screen.findByText('Upcoming (0)')).toBeInTheDocument();
  });

  it('"Keep my spot" closes without cancelling', async () => {
    const { user } = renderPage();
    await user.click(await screen.findByRole('button', { name: 'Cancel spot' }));
    const sheet = await screen.findByRole('alertdialog');
    await user.click(within(sheet).getByRole('button', { name: 'Keep my spot' }));
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
    expect(screen.getByText('Upcoming (1)')).toBeInTheDocument();
  });
});

describe('MyBookingsPage — Past', () => {
  it('tags past bookings Played / No-show / Cancelled / Cancelled by office', async () => {
    const past = (id: string, status: Booking['status'], reason: string | null = null) =>
      fakeBooking({
        id,
        status,
        cancellation_reason: reason,
        start_time: '2026-12-08T18:00:00+05:30',
        end_time: '2026-12-08T19:00:00+05:30',
        booking_date: '2026-12-08',
      });
    server.use(
      http.get(api('/me/bookings'), () =>
        HttpResponse.json<MyBookings>({
          upcoming: [],
          past: [
            past('p1', 'CONFIRMED'),
            past('p2', 'NO_SHOW'),
            past('p3', 'CANCELLED_BY_USER'),
            past('p4', 'CANCELLED_BY_ADMIN', 'Court maintenance'),
            past('p5', 'CANCELLED_BY_ADMIN', 'VERIFICATION_EXPIRED'),
            past('p6', 'CANCELLED_BY_ADMIN', 'The sports office closed Badminton Court 5.'),
          ],
          server_time: mockNow().toISOString(),
        }),
      ),
    );
    const { user } = renderPage();
    expect(await screen.findByText('No upcoming bookings')).toBeInTheDocument();
    await user.click(screen.getByRole('radio', { name: 'Past' }));

    const list = screen.getByRole('list', { name: 'Past bookings' });
    for (const tag of ['Played', 'No-show', 'Cancelled']) {
      expect(within(list).getByText(tag)).toBeInTheDocument();
    }
    expect(within(list).getAllByText('Cancelled by office')).toHaveLength(3);
    expect(within(list).getByText(/“Court maintenance”/)).toBeInTheDocument();
    // Every office cancellation shows its reason; the expiry code becomes a plain sentence.
    expect(
      within(list).getByText(
        'Your ID check runs out before this date, so this booking was cancelled.',
      ),
    ).toBeInTheDocument();
    expect(within(list).queryByText(/VERIFICATION_EXPIRED/)).not.toBeInTheDocument();
    expect(
      within(list).getByText(/“The sports office closed Badminton Court 5.”/),
    ).toBeInTheDocument();
  });
});
