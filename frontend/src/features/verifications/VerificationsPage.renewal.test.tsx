import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import { http, HttpResponse } from 'msw';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { addMonths, formatShortDate } from '@/lib/time';
import { mockToday, setClockSetting } from '@/mocks/clock';
import { db, resetDb } from '@/mocks/db';
import { server } from '@/mocks/node';
import { findUser, toAdminStudent } from '@/mocks/rules';
import { api } from '@/mocks/utils';
import { renderApp } from '@/test/app';

/*
 * ADR-012 on ID checks (AD03 / AM06) through the whole app and the mock backend: the date approval
 * gives, how it is described, calendar and clock edges, a misbehaving server, shortcuts while busy
 * and bulk approve when the server skips some or all students.
 */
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

/** Bodies of the approval requests (single PATCH and bulk POST). */
function track() {
  const patches: Array<Record<string, unknown>> = [];
  const bulk: Array<Record<string, unknown>> = [];
  server.events.on('request:start', ({ request }) => {
    const url = new URL(request.url);
    const target =
      request.method === 'PATCH' && url.pathname.endsWith('/status')
        ? patches
        : request.method === 'POST' && url.pathname.endsWith('/bulk-approve')
          ? bulk
          : null;
    if (!target) return;
    const index = target.push({}) - 1;
    void request
      .clone()
      .json()
      .then((body: Record<string, unknown>) => {
        target[index] = body;
      });
  });
  return { patches, bulk };
}

async function openQueue() {
  const app = renderApp('/admin/verifications', { persona: 'reception_admin' });
  expect(await screen.findByRole('heading', { level: 2, name: 'Riya Shah' })).toBeInTheDocument();
  return app;
}

/** "If approved, access lasts until 13 Jun 2027 (6 months from today)" as one string. */
function expiryLine() {
  return screen.getByText('If approved, access lasts until').parentElement!.textContent;
}

describe('ID checks — the date approval gives (calendar and IST edges)', () => {
  it.each([
    // Just after IST midnight on 31 Aug (UTC is still on 30 Aug): + 6 months is 29 Feb 2028.
    ['2027-08-31T00:00:30+05:30', '2028-02-29'],
    // The last minute of the year, IST.
    ['2026-12-31T23:59:30+05:30', '2027-06-30'],
    // A leap day.
    ['2028-02-29T12:00:00+05:30', '2028-08-29'],
  ])('at %s the proposal is %s, "6 months from today", and A stores it', async (now, until) => {
    vi.setSystemTime(new Date(now));
    setClockSetting('real');
    resetDb();
    const { user } = await openQueue();
    await waitFor(() =>
      expect(expiryLine()).toBe(
        `If approved, access lasts until${formatShortDate(until)}(6 months from today)Change`,
      ),
    );
    await user.keyboard('a');
    expect(await screen.findByText('Approved. Riya will get an email.')).toBeVisible();
    expect(findUser('u-riya')!.verified_until).toBe(until);
  });

  it.each([
    [1, '1 month from today'],
    [60, '60 months from today'],
  ])('follows Booking rules: %s -> "%s"', async (months, label) => {
    db.settings.verification_validity_months = months;
    await openQueue();
    await waitFor(() => expect(expiryLine()).toContain(`(${label})`));
    expect(expiryLine()).toContain(formatShortDate(addMonths(mockToday(), months)));
  });
});

describe('ID checks — a server that is slow or wrong', () => {
  it('without the server date the line stays general, and A still lets the server pick', async () => {
    server.use(
      http.get(api('/admin/home'), () =>
        HttpResponse.json({ error_code: 'SERVER_ERROR', message: 'down' }, { status: 500 }),
      ),
    );
    const { patches } = track();
    const { user } = await openQueue();
    expect(expiryLine()).toContain('(the usual renewal)');
    expect(expiryLine()).toContain(formatShortDate(addMonths(mockToday(), 6)));
    await user.keyboard('a');
    expect(await screen.findByText('Approved. Riya will get an email.')).toBeVisible();
    await waitFor(() => expect(patches[0]).toHaveProperty('status', 'APPROVED'));
    expect(patches[0]).not.toHaveProperty('verified_until');
  });

  it.each([
    ['in the past', -1, '(the usual renewal)'],
    ['today', 0, '(the usual renewal)'],
    // Exactly 1200 months on: true, and odd enough for staff to notice and use Change.
    ['100 years ahead', 1200, '(1200 months from today)'],
  ])(
    'a proposal %s is shown as the server sent it, and A lets the server decide',
    async (_label, months, words) => {
      db.settings.verification_validity_months = months;
      const { patches } = track();
      const { user } = await openQueue();
      const until = addMonths(mockToday(), months);
      await waitFor(() => expect(expiryLine()).toContain(words));
      expect(expiryLine()).toContain(formatShortDate(until));
      await user.keyboard('a');
      await waitFor(() => expect(patches[0]).toHaveProperty('status', 'APPROVED'));
      // The page never turns the server's proposal into a typed date of its own.
      expect(patches[0]).not.toHaveProperty('verified_until');
    },
  );
});

describe('ID checks — shortcuts while busy', () => {
  it('typing "a" in the one-off date field does not approve', async () => {
    const { patches } = track();
    const { user } = await openQueue();
    await user.click(screen.getByRole('button', { name: 'Change' }));
    const field = screen.getByLabelText(/Access lasts until/);
    field.focus();
    await user.keyboard('a');
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(patches).toHaveLength(0);
    expect(findUser('u-riya')!.verification_status).toBe('PENDING');
  });

  it('"a" while the reject sheet is open does not approve', async () => {
    const { patches } = track();
    const { user } = await openQueue();
    await user.keyboard('r');
    expect(
      await screen.findByRole('alertdialog', { name: 'Why are you rejecting it?' }),
    ).toBeVisible();
    await user.keyboard('a');
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(patches).toHaveLength(0);
  });

  it('R pressed while an approval is in flight cannot reject the same student', async () => {
    const { patches } = track();
    let release!: () => void;
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    server.use(
      http.patch(api('/admin/users/:id/status'), async () => {
        await gate;
        return undefined;
      }),
    );
    const { user } = await openQueue();
    await user.keyboard('a');
    await user.keyboard('r');
    const sheet = await screen.findByRole('alertdialog', { name: 'Why are you rejecting it?' });
    await user.click(within(sheet).getByRole('button', { name: 'Reject and tell Riya' }));
    release();
    expect(await screen.findByText('Approved. Riya will get an email.')).toBeVisible();
    expect(patches).toHaveLength(1);
    expect(findUser('u-riya')!.verification_status).toBe('APPROVED');
  });
});

describe('ID checks — approve several at once when the server skips students', () => {
  async function openBulk(names: string[]) {
    const app = await openQueue();
    await app.user.click(screen.getByRole('button', { name: 'Approve several at once' }));
    for (const name of names) {
      await app.user.click(screen.getByRole('checkbox', { name: `Select ${name}` }));
    }
    return app;
  }

  it('shows the date everyone gets, following the period ("1 month from today")', async () => {
    db.settings.verification_validity_months = 1;
    await openBulk([]);
    await waitFor(() =>
      expect(screen.getByText(/Everyone you approve can book until/)).toHaveTextContent(
        `Everyone you approve can book until ${formatShortDate(addMonths(mockToday(), 1))} (1 month from today)`,
      ),
    );
    expect(screen.queryByLabelText(/Access lasts until/)).not.toBeInTheDocument();
  });

  it('all skipped (new photos from both): no "Approved" toast, both named and still ticked', async () => {
    const { user } = await openBulk(['Riya Shah', 'Meera Vora']);
    findUser('u-riya')!.id_card_uploaded_at = new Date().toISOString();
    findUser('u-meera')!.id_card_uploaded_at = new Date().toISOString();
    await user.click(screen.getByRole('button', { name: 'Approve 2 students' }));
    expect(
      await screen.findByText(
        'Riya Shah, Meera Vora sent new photos after you looked, so they were not approved. Tap the name to check the new photos.',
      ),
    ).toBeVisible();
    expect(screen.queryByText(/^Approved \d/)).not.toBeInTheDocument();
    expect(screen.getByRole('checkbox', { name: 'Select Riya Shah' })).toBeChecked();
    expect(screen.getByRole('checkbox', { name: 'Select Meera Vora' })).toBeChecked();
    expect(screen.getByRole('button', { name: 'Approve 2 students' })).toBeEnabled();
    expect(findUser('u-riya')!.verification_status).toBe('PENDING');
  });

  it('some skipped: new photos are named and stay ticked, other reasons are silent, the rest approved', async () => {
    const { user } = await openBulk(['Riya Shah', 'Meera Vora', 'Diya Joshi']);
    // Someone else approved Riya meanwhile; Meera sent new photos.
    Object.assign(findUser('u-riya')!, {
      verification_status: 'APPROVED',
      verified_until: addMonths(mockToday(), 6),
    });
    findUser('u-meera')!.id_card_uploaded_at = new Date().toISOString();
    await user.click(screen.getByRole('button', { name: 'Approve 3 students' }));

    expect(await screen.findByText('Approved 1 student')).toBeVisible();
    // PR decision 3 (#179's rule): only PHOTOS_CHANGED is named; NOT_PENDING is silent.
    expect(
      screen.getByText(
        'Meera Vora sent new photos after you looked, so they were not approved. Tap the name to check the new photos.',
      ),
    ).toBeVisible();
    expect(screen.queryByText(/Riya Shah (was|sent)/)).not.toBeInTheDocument();
    expect(findUser('u-diya')!.verification_status).toBe('APPROVED');
    expect(findUser('u-meera')!.verification_status).toBe('PENDING');
    expect(screen.getByRole('checkbox', { name: 'Select Meera Vora' })).toBeChecked();
    await waitFor(() =>
      expect(screen.queryByRole('checkbox', { name: 'Select Riya Shah' })).not.toBeInTheDocument(),
    );
  });

  it.each([
    [500, 'SERVER_ERROR', /Something went wrong on our side/],
    [409, 'INVALID_STATUS_TRANSITION', /status has just changed/],
    [400, 'VERIFICATION_EXPIRY_REQUIRED', /Pick an expiry date from today to 10 years ahead\./],
  ])('a %s %s keeps every tick and approves nobody', async (status, code, message) => {
    server.use(
      http.post(api('/admin/users/bulk-approve'), () =>
        HttpResponse.json({ error_code: code, message: 'raw server text' }, { status }),
      ),
    );
    const { user } = await openBulk(['Riya Shah', 'Meera Vora']);
    await user.click(screen.getByRole('button', { name: 'Approve 2 students' }));
    expect(await screen.findByText(message)).toBeVisible();
    expect(screen.queryByText('raw server text')).not.toBeInTheDocument();
    expect(screen.getByRole('checkbox', { name: 'Select Riya Shah' })).toBeChecked();
    expect(screen.getByRole('checkbox', { name: 'Select Meera Vora' })).toBeChecked();
    expect(findUser('u-riya')!.verification_status).toBe('PENDING');
  });

  it('two clicks in the same tick on "Approve 2 students" send one request', async () => {
    const { bulk } = track();
    await openBulk(['Riya Shah', 'Meera Vora']);
    const button = screen.getByRole('button', { name: 'Approve 2 students' });
    fireEvent.click(button);
    fireEvent.click(button);
    expect(await screen.findByText('Approved 2 students')).toBeVisible();
    expect(bulk).toHaveLength(1);
    await waitFor(() => expect(bulk[0]).toHaveProperty('verified_until', null));
    expect(Object.keys(bulk[0]).sort()).toEqual(['students', 'verified_until']);
    // #41: each student once, each with the photo time the approver saw (never null).
    const sent = bulk[0].students as Array<{
      user_id: string;
      expected_id_card_uploaded_at: unknown;
    }>;
    expect(sent.map((s) => s.user_id).sort()).toEqual(['u-meera', 'u-riya']);
    for (const s of sent) {
      expect(Object.keys(s).sort()).toEqual(['expected_id_card_uploaded_at', 'user_id']);
      expect(typeof s.expected_id_card_uploaded_at).toBe('string');
    }
  });
});

describe('ID checks — bulk approve against the #41 response shape', () => {
  async function openBulk(names: string[]) {
    const app = await openQueue();
    await app.user.click(screen.getByRole('button', { name: 'Approve several at once' }));
    for (const name of names) {
      await app.user.click(screen.getByRole('checkbox', { name: `Select ${name}` }));
    }
    return app;
  }
  const approvedEntry = (id: string, fullName: string) => ({
    id,
    full_name: fullName,
    verified_until: addMonths(mockToday(), 6),
    source: 'validity_months',
  });
  const respond = (body: Record<string, unknown>) =>
    server.use(http.post(api('/admin/users/bulk-approve'), () => HttpResponse.json(body)));

  it('the toast counts approved_count; with nothing skipped the panel closes', async () => {
    respond({
      approved: [approvedEntry('u-riya', 'Riya Shah'), approvedEntry('u-meera', 'Meera Vora')],
      skipped: [],
      approved_count: 2,
    });
    const { user } = await openBulk(['Riya Shah', 'Meera Vora']);
    await user.click(screen.getByRole('button', { name: 'Approve 2 students' }));
    expect(await screen.findByText('Approved 2 students')).toBeVisible();
    await waitFor(() =>
      expect(screen.queryByRole('heading', { name: 'Select students' })).not.toBeInTheDocument(),
    );
  });

  it('an approved_count that disagrees with the list does not break the panel', async () => {
    respond({ approved: [approvedEntry('u-riya', 'Riya Shah')], skipped: [], approved_count: 3 });
    const { user } = await openBulk(['Riya Shah']);
    await user.click(screen.getByRole('button', { name: 'Approve 1 student' }));
    // The panel trusts the server's count (documented as the length of `approved`).
    expect(await screen.findByText('Approved 3 students')).toBeVisible();
    await waitFor(() =>
      expect(screen.queryByRole('heading', { name: 'Select students' })).not.toBeInTheDocument(),
    );
  });

  it('skips for NOT_FOUND / INCOMPLETE are silent and the others are counted', async () => {
    respond({
      approved: [approvedEntry('u-diya', 'Diya Joshi')],
      skipped: [
        { id: 'u-riya', reason: 'NOT_FOUND' },
        { id: 'u-meera', reason: 'INCOMPLETE' },
      ],
      approved_count: 1,
    });
    const { user } = await openBulk(['Riya Shah', 'Meera Vora', 'Diya Joshi']);
    await user.click(screen.getByRole('button', { name: 'Approve 3 students' }));
    expect(await screen.findByText('Approved 1 student')).toBeVisible();
    expect(screen.queryByText(/not approved/)).not.toBeInTheDocument();
  });

  // Product question (PR decision 3 makes non-photo skips silent): when every ticked student is
  // skipped as NOT_PENDING, the panel closes with no toast and no message at all, so the approver
  // is not told that nobody was approved. Expected here: a sentence saying so.
  it.fails(
    'all ticked students already decided by someone else: says nobody was approved',
    async () => {
      const { user } = await openBulk(['Riya Shah', 'Meera Vora']);
      for (const id of ['u-riya', 'u-meera']) {
        Object.assign(findUser(id)!, {
          verification_status: 'APPROVED',
          verified_until: addMonths(mockToday(), 6),
        });
      }
      await user.click(screen.getByRole('button', { name: 'Approve 2 students' }));
      expect(
        await screen.findByText(/nobody was approved|were not approved/i, {}, { timeout: 1500 }),
      ).toBeVisible();
    },
  );

  it('a ticked student without a photo time is not sent; the others are approved', async () => {
    const { bulk } = track();
    // A waiting list item that (against the contract) has no photo time.
    server.use(
      http.get(api('/admin/users'), () => {
        const items = ['u-riya', 'u-meera'].map((id) => toAdminStudent(findUser(id)!));
        items[0] = { ...items[0], id_card_uploaded_at: null };
        return HttpResponse.json({
          items,
          total: 2,
          page: 1,
          page_size: 25,
          waiting_count: 2,
          oldest_waiting_since: items[1].id_card_uploaded_at,
        });
      }),
    );
    const { user } = await openBulk(['Riya Shah', 'Meera Vora']);
    await user.click(screen.getByRole('button', { name: 'Approve 2 students' }));
    expect(await screen.findByText('Approved 1 student')).toBeVisible();
    await waitFor(() => expect(bulk[0]).toHaveProperty('students'));
    expect(bulk).toHaveLength(1);
    expect((bulk[0].students as Array<{ user_id: string }>).map((s) => s.user_id)).toEqual([
      'u-meera',
    ]);
    expect(findUser('u-riya')!.verification_status).toBe('PENDING');
  });
});
