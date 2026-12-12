import { fireEvent, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { db, resetDb } from '@/mocks/db';
import { server } from '@/mocks/node';
import { setPersonaId } from '@/mocks/personas';
import { ensureMockCsrfCookie } from '@/mocks/utils';
import { makeMe, makeSession, renderWithProviders } from '@/test/utils';
import BlocksPage from './BlocksPage';

// Multi-step flows against the mock backend; give them room when the whole suite runs in parallel.
vi.setConfig({ testTimeout: 20_000 });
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
  return renderWithProviders(<BlocksPage />, { session: makeSession(me) });
}

describe('BlocksPage — New block (desktop panel)', () => {
  it('names the outcome on the button from the clash check', async () => {
    const user = userEvent.setup();
    renderPage();
    const panel = await screen.findByRole('region', { name: 'New block' });

    // Default time is today 4–5 PM (mock clock 2:20 PM). Tennis Court 1 is empty then.
    await user.click(await within(panel).findByRole('button', { name: 'Tennis Court 1' }));
    expect(
      await within(panel).findByText('No one has booked these times', {}, { timeout: 3000 }),
    ).toBeInTheDocument();
    expect(within(panel).getByRole('button', { name: 'Block court' })).toBeInTheDocument();

    // Badminton Court 3 has 4 players booked at 4 PM.
    await user.click(within(panel).getByRole('button', { name: 'Badminton Court 3' }));
    const button = await within(panel).findByRole(
      'button',
      { name: 'Block & cancel 4 bookings' },
      { timeout: 3000 },
    );
    expect(within(panel).getByText('4 students have booked these times')).toBeInTheDocument();

    // Saving needs the reason students will see.
    await user.click(button);
    expect(within(panel).getByText('Write the reason students will see.')).toBeInTheDocument();
    await user.type(
      within(panel).getByRole('textbox', { name: 'Reason students will see' }),
      'Team training',
    );
    await user.click(within(panel).getByRole('button', { name: 'Block & cancel 4 bookings' }));
    expect(
      await screen.findByText('Courts blocked. 4 students get an email with your reason.'),
    ).toBeInTheDocument();
  });

  it('shows an overlapping block from the clash check, on the button too, and the refusal', async () => {
    const user = userEvent.setup();
    renderPage();
    const panel = await screen.findByRole('region', { name: 'New block' });
    // Badminton Courts 1–2 have the repeating "Practice" block 6–7 PM today.
    await user.click(await within(panel).findByRole('button', { name: 'Badminton Court 1' }));
    fireEvent.change(within(panel).getByLabelText('Starts'), { target: { value: '18:30' } });
    fireEvent.change(within(panel).getByLabelText('Ends'), { target: { value: '19:30' } });
    await user.type(
      within(panel).getByRole('textbox', { name: 'Reason students will see' }),
      'Coaching',
    );
    // The preview (can_create false + block_conflicts) explains it before saving…
    expect(
      await within(panel).findByText(
        'This overlaps another block on the same court. Change the time or edit that block.',
        {},
        { timeout: 3000 },
      ),
    ).toBeInTheDocument();
    expect(within(panel).getByText(/“Practice”$/)).toBeInTheDocument();
    // …and the button names the reason instead of "Block court" (nothing is disabled).
    const button = within(panel).getByRole('button', { name: 'Overlaps the “Practice” block' });
    const blocksBefore = db.blocks.length;
    await user.click(button);
    expect(await within(panel).findByText(/already has a block/)).toBeInTheDocument();
    expect(within(panel).getByText("The block wasn't saved")).toBeInTheDocument();
    expect(db.blocks).toHaveLength(blocksBefore);
  });
});

describe('BlocksPage — Edit block', () => {
  it('previews the edit with confirm=false, shows overlaps, then saves with confirm=true', async () => {
    const user = userEvent.setup();
    const bodies: unknown[] = [];
    server.events.on('request:start', ({ request }) => {
      if (request.method === 'PATCH')
        void request
          .clone()
          .json()
          .then((b) => bodies.push(b));
    });
    renderPage();
    // "Inter-college practice" on Badminton Court 2, 4–6 PM in two days (a Practice day 6–7 PM).
    await user.click(
      await screen.findByRole('button', { name: /^Edit block: .*Inter-college practice$/ }),
    );
    const panel = await screen.findByRole('region', { name: 'Edit block' });
    const row = db.blocks.find((b) => b.reason === 'Inter-college practice')!;
    const originalEnd = row.end_time;

    fireEvent.change(within(panel).getByLabelText('Ends'), { target: { value: '18:30' } });
    expect(
      await within(panel).findByRole(
        'button',
        { name: 'Overlaps the “Practice” block' },
        { timeout: 3000 },
      ),
    ).toBeInTheDocument();
    // The preview saved nothing.
    expect(row.end_time).toBe(originalEnd);

    fireEvent.change(within(panel).getByLabelText('Ends'), { target: { value: '17:30' } });
    const save = await within(panel).findByRole(
      'button',
      { name: 'Save changes' },
      { timeout: 3000 },
    );
    await user.click(save);
    expect(await screen.findByText('Block changed.')).toBeInTheDocument();
    expect(row.end_time).toMatch(/T17:30/);
    expect(bodies).toContainEqual(expect.objectContaining({ confirm: false }));
    expect(bodies).toContainEqual(expect.objectContaining({ end_time: '17:30', confirm: true }));
    server.events.removeAllListeners();
  });
});

describe('BlocksPage — Reception admin (#147)', () => {
  it("uses the Super admin's series limit from /me and never asks for Booking rules", async () => {
    setPersonaId('reception_admin');
    db.settings.max_block_series_days = 30;
    const paths: string[] = [];
    server.events.on('request:start', ({ request }) => paths.push(new URL(request.url).pathname));
    const base = makeMe({ id: 'u-ravi', role: 'reception_admin', full_name: 'Ravi Kumar' });
    const me = { ...base, settings: { ...base.settings, max_block_series_days: 30 } };
    renderWithProviders(<BlocksPage />, { session: makeSession(me) });
    const user = userEvent.setup();
    const panel = await screen.findByRole('region', { name: 'New block' });

    await user.click(within(panel).getByRole('switch', { name: 'Repeat every week on' }));
    expect(within(panel).getByText(/max 30 days/)).toBeInTheDocument();
    const until = within(panel).getByLabelText(/^Until/);
    const firstDay = within(panel).getByLabelText<HTMLInputElement>(/^First day/).value;
    const tooFar = new Date(`${firstDay}T00:00:00Z`);
    tooFar.setUTCDate(tooFar.getUTCDate() + 40);
    fireEvent.change(until, { target: { value: tooFar.toISOString().slice(0, 10) } });
    await user.click(await within(panel).findByRole('button', { name: 'Tennis Court 1' }));
    expect(
      await within(panel).findByText('Up to 30 days ahead. Pick an earlier day.'),
    ).toBeInTheDocument();
    expect(paths).not.toContain('/api/v1/admin/settings');
    server.events.removeAllListeners();
  });
});
