import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { VIEW_ONLY_SENTENCE } from '@/auth/roles';
import { istDateTime } from '@/lib/time';
import { mockToday } from '@/mocks/clock';
import { db, resetDb } from '@/mocks/db';
import { server } from '@/mocks/node';
import { PERSONAS, setPersonaId, type PersonaId } from '@/mocks/personas';
import { findUser, toMe } from '@/mocks/rules';
import { ensureMockCsrfCookie } from '@/mocks/utils';
import { createTestQueryClient, makeSession, renderRoutes } from '@/test/utils';
import TodayPage from './TodayPage';

/*
 * Against the mock backend at the mock clock's 2:20 PM: Badminton Court 1 at 2 PM has 3 of 4
 * players (game started 20 min ago, so No-show is allowed), and a seeded no-show at 1 PM.
 */
beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
afterEach(() => server.resetHandlers());
afterAll(() => server.close());
beforeEach(() => {
  resetDb();
  ensureMockCsrfCookie();
});

function setViewport(width: number) {
  vi.stubGlobal('matchMedia', (query: string) => ({
    matches: width >= Number(/min-width:\s*(\d+)px/.exec(query)?.[1] ?? 0),
    media: query,
    onchange: null,
    addEventListener: () => {},
    removeEventListener: () => {},
    addListener: () => {},
    removeListener: () => {},
    dispatchEvent: () => false,
  }));
}

function renderToday(persona: PersonaId) {
  setPersonaId(persona);
  const userId = PERSONAS.find((p) => p.id === persona)!.userId!;
  const me = toMe(findUser(userId)!);
  const user = userEvent.setup();
  renderRoutes([{ path: '/admin/today', element: <TodayPage /> }], {
    initialPath: '/admin/today',
    session: makeSession(me),
    queryClient: createTestQueryClient(),
  });
  return user;
}

/** A mobile game card (its accessible name also holds the player count). */
const gameCard = (court: string) => screen.getByText(court).closest('button')!;

const rosterPanel = () => screen.getByRole('region', { name: 'Badminton · Court 1' });

describe('Today — desktop board (AD02)', () => {
  it('marks a no-show with an Undo toast, and Undo gives the spot back', async () => {
    setViewport(1440);
    const user = renderToday('reception_admin');

    expect(await screen.findByRole('columnheader', { name: /Now/ })).toBeInTheDocument();
    await user.click(
      screen.getByRole('button', {
        name: /^Badminton Court 1, 2 PM \(now\): 3 of 4 players booked/,
      }),
    );
    const panel = rosterPanel();
    expect(within(panel).getByText('3 of 4 players booked')).toBeInTheDocument();
    expect(within(panel).getByText(/1 spot free — students can still book/)).toBeInTheDocument();
    expect(within(panel).getByText(/started 20 min ago/)).toBeInTheDocument();

    const noShowButtons = within(panel).getAllByRole('button', { name: /^No-show, / });
    expect(noShowButtons).toHaveLength(3);
    const name = noShowButtons[0].getAttribute('aria-label')!.replace('No-show, ', '');
    await user.click(noShowButtons[0]);

    expect(await screen.findByText(`${name} marked as no-show`)).toBeInTheDocument();
    expect(
      await within(rosterPanel()).findByRole('button', { name: `Undo no-show, ${name}` }),
    ).toBeInTheDocument();
    expect(within(rosterPanel()).getByText('2 of 4 players booked')).toBeInTheDocument();
    const booking = db.bookings.find(
      (b) => findUser(b.user_id)?.full_name === name && b.venue_id === 1 && b.status === 'NO_SHOW',
    );
    expect(booking).toBeDefined();

    // The toast's Undo (not the row's "Undo no-show, …").
    await user.click(screen.getByRole('button', { name: 'Undo' }));
    expect(
      await screen.findByText(`No-show undone. ${name} has their spot back.`),
    ).toBeInTheDocument();
    expect(
      await within(rosterPanel()).findByRole('button', { name: `No-show, ${name}` }),
    ).toBeInTheDocument();
    expect(booking!.status).toBe('CONFIRMED');
  });

  it('cancels one booking only with a reason (quieter action)', async () => {
    setViewport(1440);
    const user = renderToday('super_admin');
    await user.click(
      await screen.findByRole('button', {
        name: /^Badminton Court 1, 4 PM: 1 of 4 players booked/,
      }),
    );
    expect(within(rosterPanel()).getByText(/No-show from 4:10 PM/)).toBeInTheDocument();
    await user.click(within(rosterPanel()).getByRole('button', { name: 'Cancel a booking…' }));

    const sheet = screen.getByRole('alertdialog', { name: 'Cancel a booking' });
    const submit = within(sheet).getByRole('button', { name: /^Cancel .+'s booking$/ });
    await user.click(submit);
    expect(within(sheet).getByText('Write the reason the student will see.')).toBeInTheDocument();
    fireEvent.change(within(sheet).getByLabelText(/Reason the student will see/), {
      target: { value: 'Court needs repair' },
    });
    await user.click(submit);

    expect(
      await screen.findByText(/booking was cancelled\. We've emailed them/),
    ).toBeInTheDocument();
    const cancelled = db.bookings.filter(
      (b) => b.status === 'CANCELLED_BY_ADMIN' && b.cancellation_reason === 'Court needs repair',
    );
    expect(cancelled).toHaveLength(1);
  });

  it('tells staff to refresh when the student cancelled first (INVALID_OVERRIDE)', async () => {
    setViewport(1440);
    const user = renderToday('super_admin');
    await user.click(
      await screen.findByRole('button', {
        name: /^Badminton Court 1, 4 PM: 1 of 4 players booked/,
      }),
    );
    await user.click(within(rosterPanel()).getByRole('button', { name: 'Cancel a booking…' }));
    const sheet = screen.getByRole('alertdialog', { name: 'Cancel a booking' });
    fireEvent.change(within(sheet).getByLabelText(/Reason the student will see/), {
      target: { value: 'Court needs repair' },
    });
    // The student's self-cancel wins the race just before staff submit.
    const start = Date.parse(istDateTime(mockToday(), '16:00'));
    for (const b of db.bookings) {
      if (b.venue_id === 1 && Date.parse(b.start_time) === start && b.status === 'CONFIRMED') {
        b.status = 'CANCELLED_BY_USER';
      }
    }
    await user.click(within(sheet).getByRole('button', { name: /^Cancel .+'s booking$/ }));
    expect(
      await within(sheet).findByText(
        'This booking has already changed — the student or another staff member may have just acted. Refresh to see the latest.',
      ),
    ).toBeInTheDocument();
    expect(db.bookings.some((b) => b.cancellation_reason === 'Court needs repair')).toBe(false);
  });
});

describe('Today — View only (AD11, AM12)', () => {
  it('shows the same rosters with read-only tags and no action buttons', async () => {
    setViewport(1440);
    const user = renderToday('view_only');
    await user.click(
      await screen.findByRole('button', {
        name: 'Badminton Court 1, 1 PM: 1 of 4 players booked, 1 no-show',
      }),
    );
    const panel = rosterPanel();
    expect(
      within(panel)
        .getAllByRole('button')
        .map((b) => b.getAttribute('aria-label') ?? b.textContent),
    ).toEqual(['Close roster']);
    expect(within(panel).getAllByText('Booked')).toHaveLength(1);
    expect(within(panel).getByText('No-show')).toBeInTheDocument();
    expect(within(panel).getByText(VIEW_ONLY_SENTENCE)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: /Cancel a booking/ })).not.toBeInTheDocument();
  });

  it('mobile: game cards for "Now" open a bottom-sheet roster without buttons', async () => {
    const user = renderToday('view_only');
    expect(await screen.findByRole('radio', { name: /Now · 2 PM/ })).toBeChecked();
    await user.click(gameCard('Badminton · Court 1'));
    const sheet = screen.getByRole('dialog', { name: 'Badminton · Court 1' });
    expect(within(sheet).queryByRole('button', { name: /No-show/ })).not.toBeInTheDocument();
    expect(within(sheet).getAllByText('Booked')).toHaveLength(3);
  });
});

describe('Today — mobile (AM02, AM03)', () => {
  it('lists the next hour and shows the closed court as Closed · practice', async () => {
    const user = renderToday('reception_admin');
    await screen.findByRole('radio', { name: /Now · 2 PM/ });
    await user.click(screen.getByRole('radio', { name: 'Later' }));
    await waitFor(() => expect(screen.getAllByText('Closed · practice')).toHaveLength(2));
    await user.click(screen.getByRole('radio', { name: /Now · 2 PM/ }));
    await user.click(gameCard('Badminton · Court 1'));
    const sheet = screen.getByRole('dialog', { name: 'Badminton · Court 1' });
    expect(within(sheet).getAllByRole('button', { name: /^No-show, / })).toHaveLength(3);
  });
});
