import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import { mockNow } from '@/mocks/clock';
import { db, resetDb } from '@/mocks/db';
import { server } from '@/mocks/node';
import { setPersonaId } from '@/mocks/personas';
import { ensureMockCsrfCookie } from '@/mocks/utils';
import { makeMe, makeSession, renderWithProviders } from '@/test/utils';
import VenuesPage from './VenuesPage';

beforeAll(() => server.listen({ onUnhandledFrame: 'error' }));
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

  it('keeps capacity changes until "Save changes"', async () => {
    const user = userEvent.setup();
    renderPage();
    await user.click(
      await screen.findByRole('button', {
        name: 'Increase Players per time slot on Badminton Court 2',
      }),
    );
    const bar = screen.getByRole('region', { name: 'Unsaved changes' });
    expect(bar).toHaveTextContent('You changed 1 court');
    expect(db.venues.find((v) => v.id === 2)?.capacity).toBe(4);
    await user.click(within(bar).getByRole('button', { name: 'Save changes' }));
    expect(await screen.findByText(/Saved. New bookings use the new numbers/)).toBeInTheDocument();
    expect(db.venues.find((v) => v.id === 2)?.capacity).toBe(5);
  });
});
