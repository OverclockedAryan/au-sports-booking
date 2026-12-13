import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { mockNow } from '@/mocks/clock';
import { db, resetDb } from '@/mocks/db';
import { server } from '@/mocks/node';
import { setPersonaId } from '@/mocks/personas';
import { ensureMockCsrfCookie } from '@/mocks/utils';
import { makeMe, makeSession, renderWithProviders } from '@/test/utils';
import VenuesPage from './VenuesPage';

beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
afterEach(() => server.resetHandlers());
afterAll(() => server.close());
beforeEach(() => {
  resetDb();
  ensureMockCsrfCookie();
  setPersonaId('super_admin');
});

function renderPage() {
  const me = makeMe({ id: 'u-sonia', role: 'super_admin', full_name: 'Sonia Mehta' });
  return renderWithProviders(<VenuesPage />, { session: makeSession(me) });
}

/** Future CONFIRMED bookings on a court — what closing it auto-cancels. */
function upcomingOn(venueId: number) {
  const now = mockNow().getTime();
  return db.bookings.filter(
    (b) => b.venue_id === venueId && b.status === 'CONFIRMED' && Date.parse(b.end_time) > now,
  );
}

describe('VenuesPage — Courts & spots', () => {
  it('asks before closing a court, naming how many bookings it cancels', async () => {
    const user = userEvent.setup();
    renderPage();
    const count = upcomingOn(3).length;
    expect(count).toBeGreaterThan(1);

    await user.click(
      await screen.findByRole('switch', { name: 'Badminton Court 3 open for bookings' }),
    );
    const dialog = await screen.findByRole('alertdialog', { name: 'Close Badminton Court 3?' });
    expect(
      await within(dialog).findByText(
        `Closing Badminton Court 3 cancels ${count} bookings (including any game still on) and emails those students that the court was closed.`,
      ),
    ).toBeInTheDocument();
    // The preview saved nothing.
    expect(db.venues.find((v) => v.id === 3)?.is_active).toBe(true);

    await user.type(within(dialog).getByLabelText(/Note for staff/), 'Net repair');
    await user.click(
      within(dialog).getByRole('button', { name: `Close court & cancel ${count} bookings` }),
    );
    expect(await screen.findByText(/Badminton Court 3 is closed/)).toBeInTheDocument();
    expect(db.venues.find((v) => v.id === 3)).toMatchObject({
      is_active: false,
      maintenance_note: 'Net repair',
    });
    expect(upcomingOn(3)).toHaveLength(0);
    // Each cancelled booking carries a reason naming the closure (it is also what is emailed).
    const reasons = new Set(
      db.bookings
        .filter((b) => b.venue_id === 3 && b.status === 'CANCELLED_BY_ADMIN')
        .map((b) => b.cancellation_reason),
    );
    expect(reasons).toContain('The sports office closed Badminton Court 3.');
  });

  it('refuses a new court under an inactive sport with the plain SPORT_INACTIVE copy', async () => {
    const user = userEvent.setup();
    db.sports.find((s) => s.id === 3)!.is_active = false;
    renderPage();
    await user.click(await screen.findByRole('button', { name: 'Add a court' }));
    const dialog = await screen.findByRole('dialog', { name: 'Add a court' });
    await user.selectOptions(within(dialog).getByLabelText('Sport'), 'Tennis (inactive)');
    await user.type(within(dialog).getByRole('textbox', { name: 'Court name' }), 'Court 2');
    await user.click(within(dialog).getByRole('button', { name: 'Add court' }));
    expect(
      await within(dialog).findByText(
        'This sport is closed. Open the sport first, then add or reopen its courts.',
      ),
    ).toBeInTheDocument();
    expect(db.venues.some((v) => v.sport_id === 3 && v.name === 'Court 2')).toBe(false);
  });

  it('says "Close court" when nobody is booked', async () => {
    const user = userEvent.setup();
    db.bookings = db.bookings.filter((b) => b.venue_id !== 6);
    renderPage();
    await user.click(
      await screen.findByRole('switch', { name: 'Table tennis Table 2 open for bookings' }),
    );
    const dialog = await screen.findByRole('alertdialog', { name: 'Close Table tennis Table 2?' });
    expect(await within(dialog).findByRole('button', { name: 'Close court' })).toBeInTheDocument();
  });

  it('hides the capacity control: whole courts say so, sample shared courts show their spots', async () => {
    renderPage();
    const tennis = await screen.findByRole('region', { name: /^Tennis/ });
    // Every court is a whole court for now (#61); nothing changes the players per slot (#152).
    expect(screen.queryByRole('radio', { name: 'Shared spots' })).not.toBeInTheDocument();
    expect(screen.queryByRole('radio', { name: 'Whole court' })).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Players per time slot/ })).not.toBeInTheDocument();
    expect(screen.queryByRole('region', { name: 'Unsaved changes' })).not.toBeInTheDocument();
    expect(within(tennis).getByText('Whole court · 1 booking takes the court')).toBeInTheDocument();
    const badminton = screen.getByRole('region', { name: /^Badminton/ });
    expect(
      within(badminton).getAllByText('Shared spots · 4 players per time slot').length,
    ).toBeGreaterThan(0);
  });

  it('adds a court without sending a capacity, so it is a whole court', async () => {
    const user = userEvent.setup();
    const fetchSpy = vi.spyOn(globalThis, 'fetch');
    renderPage();
    await user.click(await screen.findByRole('button', { name: 'Add a court' }));
    const dialog = await screen.findByRole('dialog', { name: 'Add a court' });
    expect(within(dialog).queryByRole('radio')).not.toBeInTheDocument();
    expect(within(dialog).queryByRole('button', { name: /Increase/ })).not.toBeInTheDocument();
    expect(
      within(dialog).getByText('Whole court: one booking takes the whole court.'),
    ).toBeInTheDocument();
    await user.selectOptions(within(dialog).getByLabelText('Sport'), 'Tennis');
    await user.type(within(dialog).getByRole('textbox', { name: 'Court name' }), 'Court 2');
    await user.click(within(dialog).getByRole('button', { name: 'Add court' }));

    expect(await screen.findByText(/Tennis Court 2 added/)).toBeInTheDocument();
    const post = fetchSpy.mock.calls.find(
      ([url, init]) =>
        typeof url === 'string' && url.endsWith('/admin/venues') && init?.method === 'POST',
    );
    const body = post?.[1]?.body;
    expect(typeof body === 'string' ? JSON.parse(body) : body).toEqual({
      sport_id: 3,
      name: 'Court 2',
      is_active: true,
    });
    expect(db.venues.find((v) => v.sport_id === 3 && v.name === 'Court 2')).toMatchObject({
      capacity: 1,
      is_active: true,
    });
    fetchSpy.mockRestore();
  });
});
