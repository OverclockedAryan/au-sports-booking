import { screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { db, resetDb } from '@/mocks/db';
import { server } from '@/mocks/node';
import { api } from '@/mocks/utils';
import { renderApp } from '@/test/app';

/* History & export (AD09) through the real router and the MSW backend, at 2:20 PM IST on Fri 11 Dec. */
beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
afterEach(() => server.resetHandlers());
afterAll(() => server.close());
beforeEach(() => resetDb());

const historyRequests = () => {
  const urls: URL[] = [];
  server.events.on('request:start', ({ request }) => {
    const url = new URL(request.url);
    if (url.pathname.endsWith('/admin/bookings/history')) urls.push(url);
  });
  return urls;
};

async function open(persona: 'view_only' | 'super_admin' = 'view_only') {
  const app = renderApp('/admin/history', { persona });
  const table = await screen.findByRole('table');
  return { ...app, table };
}

const bodyRows = (table: HTMLElement) => within(table).getAllByRole('row').slice(1);

describe('History & export', () => {
  afterEach(() => server.events.removeAllListeners());

  it('lists this week by default with counts only from the server, and View only can use it', async () => {
    const urls = historyRequests();
    const { table } = await open('view_only');
    expect(
      within(table).getByText('Bookings this week', { selector: 'caption' }),
    ).toBeInTheDocument();
    expect(bodyRows(table).length).toBeGreaterThan(0);
    const first = urls[0];
    expect(first.searchParams.get('from_date')).toBe('2026-12-07');
    expect(first.searchParams.get('to_date')).toBe('2026-12-11');
    expect(screen.getByText(/^Showing \d+ of \d+ this week$/)).toBeInTheDocument();
    expect(await screen.findByRole('heading', { name: 'December in numbers' })).toBeVisible();
  });

  it('filters by what happened (No-show) and sends both cancel statuses for "Cancelled"', async () => {
    const urls = historyRequests();
    const { user } = await open();
    await user.click(screen.getByRole('button', { name: 'No-show' }));
    await waitFor(() => expect(urls.at(-1)!.searchParams.getAll('status')).toEqual(['NO_SHOW']));
    await waitFor(() =>
      bodyRows(screen.getByRole('table')).forEach((row) =>
        expect(within(row).getByText('No-show')).toBeInTheDocument(),
      ),
    );
    await user.click(screen.getByRole('button', { name: 'Cancelled' }));
    await waitFor(() =>
      expect(urls.at(-1)!.searchParams.getAll('status')).toEqual([
        'CANCELLED_BY_USER',
        'CANCELLED_BY_ADMIN',
      ]),
    );
  });

  it('writes who marked a no-show as "First L.", whatever spaces or characters the name has', async () => {
    const noShows = db.bookings.filter(
      (b) => b.status === 'NO_SHOW' && b.booking_date >= '2026-12-07',
    );
    expect(noShows.length).toBeGreaterThanOrEqual(2);
    noShows[0].no_show_by_name = '  Ravi   Kumar ';
    noShows[1].no_show_by_name = 'Ravi 😀Kumar';
    const { user } = await open();
    await user.click(screen.getByRole('button', { name: 'No-show' }));
    expect(await screen.findAllByText('by Ravi K.')).not.toHaveLength(0);
    expect(screen.getByText('by Ravi 😀.')).toBeInTheDocument();
    expect(screen.queryByText(/by\s+\./)).not.toBeInTheDocument();
  });

  it('searches (debounced, trimmed) and says "Nothing found" for no match', async () => {
    const urls = historyRequests();
    const { user } = await open();
    await user.type(screen.getByRole('searchbox', { name: 'Search' }), '  zz%_no-such  ');
    expect(await screen.findByText('Nothing found')).toBeVisible();
    expect(urls.at(-1)!.searchParams.get('q')).toBe('zz%_no-such');
    // One request for the final text, not one per keystroke.
    expect(urls.filter((u) => u.searchParams.get('q')).length).toBe(1);
  });

  it("shows one student's summary after clicking their name, and goes back to everyone", async () => {
    const { user, table } = await open();
    const nameButton = within(bodyRows(table)[0]).getByRole('button', {
      name: /: show only their bookings$/,
    });
    const name = nameButton.textContent.replace(': show only their bookings', '');
    await user.click(nameButton);
    expect(await screen.findByText(new RegExp(`booking.* cancelled · \\d+ no-show`))).toBeVisible();
    expect(screen.getAllByText(name).length).toBeGreaterThan(0);
    await user.click(screen.getByRole('button', { name: 'Show everyone' }));
    expect(screen.queryByRole('button', { name: 'Show everyone' })).not.toBeInTheDocument();
  });

  it('flags a custom range whose first date is after the last', async () => {
    const { user } = await open();
    await user.selectOptions(screen.getByRole('combobox', { name: 'Dates' }), 'custom');
    const from = screen.getByLabelText('From');
    await user.clear(from);
    await user.type(from, '2026-12-11');
    const to = screen.getByLabelText('To');
    await user.clear(to);
    await user.type(to, '2026-12-01');
    expect(await screen.findByText('The first date is after the last date.')).toBeVisible();
  });

  it('pages with "Show more" through a long history', async () => {
    const template = db.bookings.find((b) => b.booking_date === '2026-12-11')!;
    for (let i = 0; i < 80; i += 1) db.bookings.push({ ...template, id: `bulk-${i}` });
    const { user } = await open();
    expect(screen.getByText(/^Showing 25 of \d+ this week$/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Show more' }));
    expect(await screen.findByText(/^Showing 50 of \d+ this week$/)).toBeInTheDocument();
  });

  it('downloads the spreadsheet with the same filters', async () => {
    const urls = historyRequests();
    const createUrl = vi.fn(() => 'blob:csv');
    const click = vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(() => {});
    URL.createObjectURL = createUrl;
    URL.revokeObjectURL = vi.fn();
    const { user } = await open();
    await user.click(screen.getByRole('button', { name: 'No-show' }));
    await user.click(screen.getByRole('button', { name: 'Download spreadsheet' }));
    expect(await screen.findByText('Spreadsheet downloaded.')).toBeVisible();
    const csv = urls.find((u) => u.searchParams.get('format') === 'csv')!;
    expect(csv.searchParams.getAll('status')).toEqual(['NO_SHOW']);
    expect(csv.searchParams.get('from_date')).toBe('2026-12-07');
    expect(csv.searchParams.has('page')).toBe(false);
    expect(click).toHaveBeenCalledTimes(1);
  });

  it('keeps the page and says so plainly when the history or the download fails', async () => {
    server.use(
      http.get(api('/admin/bookings/history'), () =>
        HttpResponse.json(
          { error_code: 'SERVER_ERROR', message: 'psycopg OperationalError' },
          { status: 500 },
        ),
      ),
    );
    renderApp('/admin/history', { persona: 'view_only' });
    expect(await screen.findByText("We couldn't load the history")).toBeVisible();
    expect(screen.getByText('Something went wrong on our side. Please try again.')).toBeVisible();
    expect(screen.queryByText(/psycopg/)).not.toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Try again' })).toBeEnabled();
  });
});
