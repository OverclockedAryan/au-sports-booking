import { fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http } from 'msw';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import type { BulkApproveInput } from '@/lib/api/types';
import { addDays, formatShortDate } from '@/lib/time';
import { mockToday } from '@/mocks/clock';
import { db, resetDb } from '@/mocks/db';
import { server } from '@/mocks/node';
import { PERSONAS, setPersonaId, type PersonaId } from '@/mocks/personas';
import { addMonths, findUser, toMe } from '@/mocks/rules';
import { api, apiError, ensureMockCsrfCookie } from '@/mocks/utils';
import { createTestQueryClient, makeSession, renderRoutes } from '@/test/utils';
import VerificationsPage from './VerificationsPage';

/*
 * Mock backend: 7 students waiting, oldest first (Riya Shah 49 h, Meera Vora 30 h, Diya Joshi …).
 * Approved access lasts 6 months (ADR-012), so approving needs no date.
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

function renderIdChecks(persona: PersonaId = 'reception_admin') {
  setPersonaId(persona);
  const userId = PERSONAS.find((p) => p.id === persona)!.userId!;
  const me = toMe(findUser(userId)!);
  const user = userEvent.setup();
  renderRoutes([{ path: '/admin/verifications', element: <VerificationsPage /> }], {
    initialPath: '/admin/verifications',
    session: makeSession(me),
    queryClient: createTestQueryClient(),
  });
  return user;
}

const reviewHeading = (name: string) => screen.findByRole('heading', { level: 2, name });

describe('ID checks — desktop review (AD03)', () => {
  it('rejects with a one-tap reason, previews what the student reads, then opens the next', async () => {
    setViewport(1440);
    const user = renderIdChecks();
    expect(await reviewHeading('Riya Shah')).toBeInTheDocument();
    expect(screen.getByText('Student 1 of 7')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Waiting\s*7/ })).toHaveAttribute(
      'aria-pressed',
      'true',
    );

    await user.click(screen.getByRole('button', { name: 'Reject…' }));
    const sheet = screen.getByRole('alertdialog', { name: 'Why are you rejecting it?' });
    expect(
      within(sheet).getByText(
        'Riya will see: “Your photo is blurry or too dark. Please retake it in good light.”',
      ),
    ).toBeInTheDocument();

    await user.click(within(sheet).getByRole('radio', { name: "Name doesn't match" }));
    expect(
      within(sheet).getByText(
        "Riya will see: “The name on the ID card doesn't match your AU account. Please send photos of your own AU ID card.”",
      ),
    ).toBeInTheDocument();

    await user.click(within(sheet).getByRole('radio', { name: 'Other — write a short message' }));
    expect(within(sheet).getByText(/Riya will see:/)).toHaveTextContent(
      'Riya will see: your message',
    );
    await user.click(within(sheet).getByRole('button', { name: 'Reject and tell Riya' }));
    expect(
      within(sheet).getByText('Write a short message for Riya (5 to 300 characters).'),
    ).toBeInTheDocument();
    fireEvent.change(within(sheet).getByLabelText(/Message for Riya/), {
      target: { value: 'Please send both sides of the card.' },
    });
    expect(
      within(sheet).getByText('Riya will see: “Please send both sides of the card.”'),
    ).toBeInTheDocument();
    await user.click(within(sheet).getByRole('button', { name: 'Reject and tell Riya' }));

    expect(await screen.findByText('Rejected. Riya will get an email.')).toBeInTheDocument();
    expect(findUser('u-riya')).toMatchObject({
      verification_status: 'REVOKED',
      rejection_code: 'OTHER',
      rejection_reason: 'Please send both sides of the card.',
    });
    expect(await reviewHeading('Meera Vora')).toBeInTheDocument();
  });

  it('keyboard: A approves for the usual 6 months and opens the next', async () => {
    setViewport(1440);
    const user = renderIdChecks();
    expect(await reviewHeading('Riya Shah')).toBeInTheDocument();
    const sixMonths = addMonths(mockToday(), 6);
    expect(screen.getByText('If approved, access lasts until')).toBeInTheDocument();
    expect(screen.getByText(formatShortDate(sixMonths))).toBeInTheDocument();
    expect(await screen.findByText('(6 months from today)')).toBeInTheDocument();
    expect(screen.queryByText('Not set yet')).not.toBeInTheDocument();
    expect(screen.queryByLabelText(/Access lasts until/)).not.toBeInTheDocument();

    await user.keyboard('a');

    expect(await screen.findByText('Approved. Riya will get an email.')).toBeInTheDocument();
    expect(findUser('u-riya')).toMatchObject({
      verification_status: 'APPROVED',
      verified_until: sixMonths,
    });
    expect(await reviewHeading('Meera Vora')).toBeInTheDocument();

    await user.keyboard('{ArrowRight}');
    expect(await reviewHeading('Diya Joshi')).toBeInTheDocument();
  });

  it('lets the approver pick a different last day for one student', async () => {
    setViewport(1440);
    const user = renderIdChecks();
    expect(await reviewHeading('Riya Shah')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Change' }));
    const until = addDays(mockToday(), 45);
    fireEvent.change(screen.getByLabelText(/Access lasts until/), { target: { value: until } });
    expect(screen.getByText('(you picked this)')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Approve ID' }));

    expect(await screen.findByText('Approved. Riya will get an email.')).toBeInTheDocument();
    expect(findUser('u-riya')).toMatchObject({
      verification_status: 'APPROVED',
      verified_until: until,
    });
  });

  it('refuses to approve photos the student replaced after they were opened, and stays on them', async () => {
    setViewport(1440);
    const user = renderIdChecks();
    expect(await reviewHeading('Riya Shah')).toBeInTheDocument();
    // Riya re-uploads while the approver is looking at the old photos.
    findUser('u-riya')!.id_card_uploaded_at = new Date().toISOString();

    await user.keyboard('a');

    expect(
      await screen.findByText(
        'This student has sent new photos since you opened them. Please look again.',
      ),
    ).toBeInTheDocument();
    expect(findUser('u-riya')!.verification_status).toBe('PENDING');
    expect(screen.getByRole('heading', { level: 2, name: 'Riya Shah' })).toBeInTheDocument();
  });
});

describe('ID checks — approve with and without a date', () => {
  it('approves without sending a date when the server proposes one, and says who gets the email', async () => {
    setViewport(1440);
    let body: Record<string, unknown> | null = null;
    server.use(
      http.patch(api('/admin/users/:id/status'), async ({ request }) => {
        body = (await request.clone().json()) as Record<string, unknown>;
        return undefined;
      }),
    );
    const user = renderIdChecks();
    expect(await reviewHeading('Riya Shah')).toBeInTheDocument();
    expect(await screen.findByText('(6 months from today)')).toBeInTheDocument();
    await user.keyboard('a');
    expect(await screen.findByText('Approved. Riya will get an email.')).toBeInTheDocument();
    // The proposed date is the server's to apply; the stale-click and new-photos guards are
    // always sent (the latter is the upload time of the photos on screen).
    const sent = body as unknown as Record<string, string>;
    expect(Object.keys(sent).sort()).toEqual([
      'expected_id_card_uploaded_at',
      'expected_status',
      'status',
    ]);
    expect(sent).toMatchObject({ status: 'APPROVED', expected_status: 'PENDING' });
    expect(Date.parse(sent.expected_id_card_uploaded_at)).toBe(
      Date.parse(findUser('u-riya')!.id_card_uploaded_at!),
    );
    expect(await reviewHeading('Meera Vora')).toBeInTheDocument();
  });

  it('opens the date field with the error when the API answers VERIFICATION_EXPIRY_REQUIRED', async () => {
    setViewport(1440);
    server.use(
      http.patch(api('/admin/users/:id/status'), () =>
        apiError(400, 'VERIFICATION_EXPIRY_REQUIRED', 'Pick the date.'),
      ),
    );
    const user = renderIdChecks();
    expect(await reviewHeading('Riya Shah')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Approve ID' }));
    const field = await screen.findByLabelText(/Access lasts until/);
    expect(field).toHaveFocus();
    expect(
      screen.getByText('Pick an expiry date from today to 10 years ahead.'),
    ).toBeInTheDocument();
  });

  it('says "Someone else already checked this student." on a 409 and opens the next one', async () => {
    setViewport(1440);
    server.use(
      http.patch(api('/admin/users/:id/status'), () =>
        apiError(409, 'INVALID_STATUS_TRANSITION', 'changed'),
      ),
    );
    const user = renderIdChecks();
    expect(await reviewHeading('Riya Shah')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Reject…' }));
    const sheet = screen.getByRole('alertdialog', { name: 'Why are you rejecting it?' });
    await user.click(within(sheet).getByRole('button', { name: 'Reject and tell Riya' }));
    expect(
      await screen.findByText('Someone else already checked this student.'),
    ).toBeInTheDocument();
    // The sheet closes and the next student opens (the mock still lists Riya: the 409 was faked).
    expect(screen.queryByRole('alertdialog')).not.toBeInTheDocument();
  });

  it('sends reason_code, the previewed reason and expected_status when rejecting', async () => {
    setViewport(1440);
    let body: Record<string, unknown> | null = null;
    server.use(
      http.patch(api('/admin/users/:id/status'), async ({ request }) => {
        body = (await request.clone().json()) as Record<string, unknown>;
        return undefined;
      }),
    );
    const user = renderIdChecks();
    await reviewHeading('Riya Shah');
    await user.click(screen.getByRole('button', { name: 'Reject…' }));
    const sheet = screen.getByRole('alertdialog', { name: 'Why are you rejecting it?' });
    await user.click(within(sheet).getByRole('radio', { name: 'Not an AU ID card' }));
    await user.click(within(sheet).getByRole('button', { name: 'Reject and tell Riya' }));
    await screen.findByText('Rejected. Riya will get an email.');
    expect(body).toEqual({
      status: 'REVOKED',
      reason_code: 'NOT_AU_ID',
      reason:
        "This doesn't look like an Ahmedabad University ID card. Please send photos of the front and back of your AU ID card.",
      expected_status: 'PENDING',
    });
  });
});

describe('ID checks — a quick double approve or reject', () => {
  function countStatusPatches() {
    const calls: string[] = [];
    server.events.on('request:start', ({ request }) => {
      if (request.method === 'PATCH' && /\/admin\/users\/[^/]+\/status$/.test(request.url)) {
        calls.push(request.url);
      }
    });
    return calls;
  }
  afterEach(() => server.events.removeAllListeners());

  it('A pressed twice before the page updates approves once and opens the very next student', async () => {
    setViewport(1440);
    const calls = countStatusPatches();
    renderIdChecks();
    expect(await reviewHeading('Riya Shah')).toBeInTheDocument();

    fireEvent.keyDown(window, { key: 'a' });
    fireEvent.keyDown(window, { key: 'a' });

    expect(await screen.findByText('Approved. Riya will get an email.')).toBeInTheDocument();
    expect(await reviewHeading('Meera Vora')).toBeInTheDocument();
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(calls).toHaveLength(1);
    expect(
      screen.queryByText('Someone else already checked this student.'),
    ).not.toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 2, name: 'Meera Vora' })).toBeInTheDocument();
  });

  it('Reject tapped twice before the page updates rejects once', async () => {
    setViewport(1440);
    const calls = countStatusPatches();
    const user = renderIdChecks();
    expect(await reviewHeading('Riya Shah')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Reject…' }));
    const sheet = screen.getByRole('alertdialog', { name: 'Why are you rejecting it?' });
    const button = within(sheet).getByRole('button', { name: 'Reject and tell Riya' });

    fireEvent.click(button);
    fireEvent.click(button);

    expect(await screen.findByText('Rejected. Riya will get an email.')).toBeInTheDocument();
    expect(await reviewHeading('Meera Vora')).toBeInTheDocument();
    await new Promise((resolve) => setTimeout(resolve, 50));
    expect(calls).toHaveLength(1);
    expect(
      screen.queryByText('Someone else already checked this student.'),
    ).not.toBeInTheDocument();
  });
});

describe('ID checks — a long waiting queue (more than one page)', () => {
  /** 20 more waiting students, all sent after the seeded 7: 27 in all, so page 2 has 2. */
  function seedLongQueue() {
    const aarav = findUser('u-aarav')!;
    const sent = Date.parse(aarav.id_card_uploaded_at!);
    for (let i = 1; i <= 20; i += 1) {
      db.users.push({
        ...aarav,
        id: `u-extra-${i}`,
        full_name: `Extra Student ${String(i).padStart(2, '0')}`,
        email: `extra.${i}@ahduni.edu.in`,
        id_card_uploaded_at: new Date(sent + i * 60_000).toISOString(),
      });
    }
  }

  it('numbers students across pages ("Student 26 of 27")', async () => {
    setViewport(1440);
    seedLongQueue();
    const user = renderIdChecks();
    expect(await reviewHeading('Riya Shah')).toBeInTheDocument();
    expect(screen.getByText('Student 1 of 27')).toBeInTheDocument();
    const pager = screen.getByRole('navigation', { name: 'Pages of students' });
    await user.click(within(pager).getByRole('button', { name: 'Next' }));
    expect(await reviewHeading('Extra Student 19')).toBeInTheDocument();
    expect(screen.getByText('Student 26 of 27')).toBeInTheDocument();
  });

  it('opens the last page that still has students once page 2 is emptied', async () => {
    setViewport(1440);
    seedLongQueue();
    renderIdChecks();
    expect(await reviewHeading('Riya Shah')).toBeInTheDocument();
    fireEvent.click(
      within(screen.getByRole('navigation', { name: 'Pages of students' })).getByRole('button', {
        name: 'Next',
      }),
    );
    expect(await reviewHeading('Extra Student 19')).toBeInTheDocument();
    fireEvent.keyDown(window, { key: 'a' });
    expect(await reviewHeading('Extra Student 20')).toBeInTheDocument();
    fireEvent.keyDown(window, { key: 'a' });

    // Page 2 is empty now: page 1 (25 students) opens instead of an empty page.
    expect(await reviewHeading('Riya Shah')).toBeInTheDocument();
    expect(await screen.findByText('Student 1 of 25')).toBeInTheDocument();
    expect(
      screen.queryByText('Someone else already checked this student.'),
    ).not.toBeInTheDocument();
  });

  it('does not say "someone else" when the student only moved to the previous page', async () => {
    setViewport(1440);
    seedLongQueue();
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      renderIdChecks();
      expect(await reviewHeading('Riya Shah')).toBeInTheDocument();
      fireEvent.click(
        within(screen.getByRole('navigation', { name: 'Pages of students' })).getByRole('button', {
          name: 'Next',
        }),
      );
      expect(await reviewHeading('Extra Student 19')).toBeInTheDocument();
      fireEvent.click(screen.getByRole('button', { name: /^Extra Student 19/ }));

      // Another approver decides the oldest student: everyone moves up one place, so Extra
      // Student 19 is now the last one on page 1. Nobody decided about them.
      Object.assign(findUser('u-riya')!, {
        verification_status: 'APPROVED',
        verified_until: addDays(mockToday(), 180),
      });
      await vi.advanceTimersByTimeAsync(31_000); // the waiting queue refetches every 30 s

      expect(await reviewHeading('Extra Student 20')).toBeInTheDocument();
      await vi.advanceTimersByTimeAsync(500);
      expect(
        screen.queryByText('Someone else already checked this student.'),
      ).not.toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it('still says "someone else" when the student was decided elsewhere', async () => {
    setViewport(1440);
    seedLongQueue();
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      renderIdChecks();
      expect(await reviewHeading('Riya Shah')).toBeInTheDocument();
      Object.assign(findUser('u-riya')!, {
        verification_status: 'APPROVED',
        verified_until: addDays(mockToday(), 180),
      });
      await vi.advanceTimersByTimeAsync(31_000);

      expect(
        await screen.findByText('Someone else already checked this student.'),
      ).toBeInTheDocument();
      expect(await reviewHeading('Meera Vora')).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });
});

describe('ID checks — attacks that must hold', () => {
  it('a real stale click (approved elsewhere, list not refreshed yet) says so once and opens the next', async () => {
    setViewport(1440);
    const user = renderIdChecks();
    expect(await reviewHeading('Riya Shah')).toBeInTheDocument();
    // Another approver approves Riya; this page still shows her.
    Object.assign(findUser('u-riya')!, {
      verification_status: 'APPROVED',
      verified_until: addDays(mockToday(), 30),
    });
    await user.click(screen.getByRole('button', { name: 'Approve ID' }));

    expect(
      await screen.findByText('Someone else already checked this student.'),
    ).toBeInTheDocument();
    expect(await reviewHeading('Meera Vora')).toBeInTheDocument();
    await new Promise((resolve) => setTimeout(resolve, 100));
    expect(screen.getAllByText('Someone else already checked this student.')).toHaveLength(1);
    // Our approval was not applied on top of theirs.
    expect(findUser('u-riya')!.verified_until).toBe(addDays(mockToday(), 30));
  });

  it('a past or too-far end date comes back as the date-field error, not a generic toast', async () => {
    setViewport(1440);
    const user = renderIdChecks();
    expect(await reviewHeading('Riya Shah')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Change' }));
    fireEvent.change(screen.getByLabelText(/Access lasts until/), {
      target: { value: addDays(mockToday(), -1) },
    });
    await user.click(screen.getByRole('button', { name: 'Approve ID' }));
    expect(
      await screen.findByText('Pick an expiry date from today to 10 years ahead.'),
    ).toBeInTheDocument();
    expect(screen.getByLabelText(/Access lasts until/)).toHaveFocus();
    expect(findUser('u-riya')!.verification_status).toBe('PENDING');

    // More than 10 years ahead is refused the same way (#148).
    fireEvent.change(screen.getByLabelText(/Access lasts until/), {
      target: { value: addMonths(mockToday(), 121) },
    });
    await user.click(screen.getByRole('button', { name: 'Approve ID' }));
    expect(
      await screen.findByText('Pick an expiry date from today to 10 years ahead.'),
    ).toBeInTheDocument();
    expect(findUser('u-riya')!.verification_status).toBe('PENDING');
  });

  it('shows a rejection message with markup as plain text', async () => {
    setViewport(1440);
    findUser('u-student-rejected')!.rejection_reason = '<img src=x onerror=alert(1)> Retake it.';
    const user = renderIdChecks();
    await reviewHeading('Riya Shah');
    await user.click(screen.getByRole('button', { name: /^Rejected/ }));
    expect(await reviewHeading('Rohan Gupta')).toBeInTheDocument();
    expect(
      screen.getByText(/Rohan was told: “<img src=x onerror=alert\(1\)> Retake it\.”/),
    ).toBeInTheDocument();
    expect(document.querySelector('img[src="x"]')).toBeNull();
  });

  it('names a student with no Google name yet by their AU email', async () => {
    setViewport(1440);
    Object.assign(findUser('u-riya')!, { full_name: null });
    renderIdChecks();
    expect(await reviewHeading(findUser('u-riya')!.email)).toBeInTheDocument();
  });
});

describe('ID checks — approve several at once (AM06)', () => {
  it('puts the exact count on the button and approves only the ticked students', async () => {
    setViewport(1440);
    let body: BulkApproveInput | null = null;
    server.use(
      http.post(api('/admin/users/bulk-approve'), async ({ request }) => {
        body = (await request.clone().json()) as typeof body;
        return undefined;
      }),
    );
    const user = renderIdChecks();
    await user.click(await screen.findByRole('button', { name: 'Approve several at once' }));
    expect(screen.getByRole('heading', { name: 'Select students' })).toBeInTheDocument();
    expect(
      screen.getByText(/Only tick students whose photos you have looked at/),
    ).toBeInTheDocument();
    expect(screen.getByRole('button', { name: 'Approve 0 students' })).toBeDisabled();

    await user.click(screen.getByRole('checkbox', { name: 'Select Riya Shah' }));
    expect(screen.getByRole('button', { name: 'Approve 1 student' })).toBeEnabled();
    await user.click(screen.getByRole('checkbox', { name: 'Select Meera Vora' }));
    await user.click(screen.getByRole('checkbox', { name: 'Select Aarav Patel' }));
    expect(screen.getByText('3 selected')).toBeInTheDocument();

    const until = addMonths(mockToday(), 6);
    expect(screen.getByText(/Everyone you approve can book until/)).toHaveTextContent(
      `Everyone you approve can book until ${formatShortDate(until)} (6 months from today)`,
    );
    expect(screen.queryByLabelText(/Access lasts until/)).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Approve 3 students' }));

    expect(await screen.findByText('Approved 3 students')).toBeInTheDocument();
    // #41: no date (everyone gets 6 months) and, for each student, the photos' upload time.
    const sent = body as unknown as BulkApproveInput;
    expect(sent.verified_until).toBeNull();
    expect(sent.students.map((s) => s.user_id).sort()).toEqual(['u-aarav', 'u-meera', 'u-riya']);
    for (const s of sent.students) {
      expect(Date.parse(s.expected_id_card_uploaded_at)).toBe(
        Date.parse(findUser(s.user_id)!.id_card_uploaded_at!),
      );
    }
    const approved = db.users.filter(
      (u) => u.verification_status === 'APPROVED' && u.verified_until === until,
    );
    expect(approved.map((u) => u.id).sort()).toEqual(['u-aarav', 'u-meera', 'u-riya']);
    await waitFor(() => expect(screen.getByText('Student 1 of 4')).toBeInTheDocument());
  });

  it('skips only a student whose photos changed after they were looked at; the rest are approved', async () => {
    setViewport(1440);
    const user = renderIdChecks();
    await user.click(await screen.findByRole('button', { name: 'Approve several at once' }));
    await user.click(screen.getByRole('button', { name: 'Select all' }));
    const button = screen.getByRole('button', { name: /^Approve \d+ students$/ });
    const total = Number(/\d+/.exec(button.textContent ?? '')?.[0]);
    expect(total).toBeGreaterThan(2);
    // Meera re-uploads after the approver ticked her.
    findUser('u-meera')!.id_card_uploaded_at = new Date().toISOString();

    await user.click(button);

    expect(await screen.findByText(`Approved ${total - 1} students`)).toBeInTheDocument();
    expect(
      screen.getByText(
        'Meera Vora sent new photos after you looked, so they were not approved. Tap the name to check the new photos.',
      ),
    ).toBeInTheDocument();
    expect(findUser('u-meera')!.verification_status).toBe('PENDING');
    expect(findUser('u-riya')!.verification_status).toBe('APPROVED');
    expect(screen.getByRole('checkbox', { name: 'Select Meera Vora' })).toBeChecked();
  });
});

describe('ID checks — list, paging and the waiting-queue header', () => {
  it('takes the header from waiting_count / oldest_waiting_since, whatever the filter', async () => {
    setViewport(1440);
    const user = renderIdChecks();
    await reviewHeading('Riya Shah');
    expect(screen.getByText(/^7 students waiting/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: /^Approved/ }));
    await screen.findByRole('navigation', { name: 'Pages of students' });
    expect(screen.getByText(/^7 students waiting/)).toBeInTheDocument();
  });

  it('pages through a long list with the total from the API', async () => {
    setViewport(1440);
    const user = renderIdChecks();
    await reviewHeading('Riya Shah');
    await user.click(screen.getByRole('button', { name: /^Approved/ }));
    const pager = await screen.findByRole('navigation', { name: 'Pages of students' });
    const total = db.users.filter(
      (u) =>
        u.role === 'student' &&
        u.verification_status === 'APPROVED' &&
        u.verified_until !== null &&
        u.verified_until >= mockToday(),
    ).length;
    expect(within(pager).getByText(`1–25 of ${total}`)).toBeInTheDocument();
    expect(within(pager).getByRole('button', { name: 'Previous' })).toBeDisabled();
    expect(
      screen.getByRole('button', { name: new RegExp(`^Approved\\s*${total}`) }),
    ).toBeInTheDocument();

    await user.click(within(pager).getByRole('button', { name: 'Next' }));
    expect(await screen.findByText(`26–50 of ${total}`)).toBeInTheDocument();
  });

  it('shows what a rejected student was told, from rejection.message', async () => {
    setViewport(1440);
    const user = renderIdChecks();
    await reviewHeading('Riya Shah');
    await user.click(screen.getByRole('button', { name: /^Rejected/ }));
    expect(await reviewHeading('Rohan Gupta')).toBeInTheDocument();
    expect(
      screen.getByText(/Rohan was told: “The photo is blurry or too dark/),
    ).toBeInTheDocument();
  });

  it('does not send a one-letter search (the API needs 2), and says so', async () => {
    setViewport(1440);
    const user = renderIdChecks();
    await reviewHeading('Riya Shah');
    await user.type(screen.getByRole('searchbox', { name: 'Search name or email' }), 'm');
    expect(screen.getByText('Type at least 2 letters to search.')).toBeInTheDocument();
    expect(screen.getByRole('heading', { level: 2, name: 'Riya Shah' })).toBeInTheDocument();
    await user.type(screen.getByRole('searchbox', { name: 'Search name or email' }), 'ee');
    expect(await reviewHeading('Meera Vora')).toBeInTheDocument();
    expect(screen.queryByText('Type at least 2 letters to search.')).not.toBeInTheDocument();
  });
});

describe('ID checks — other statuses', () => {
  it('extends an expired student; only Super admins see "Delete ID photos…"', async () => {
    setViewport(1440);
    const user = renderIdChecks('reception_admin');
    await reviewHeading('Riya Shah');
    await user.click(screen.getByRole('button', { name: /^Expired/ }));
    expect(await reviewHeading('Vikram Nair')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Delete ID photos…' })).not.toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Extend access' }));
    const until = addDays(mockToday(), 90);
    fireEvent.change(screen.getByLabelText('Last day this student can book'), {
      target: { value: until },
    });
    await user.click(screen.getByRole('button', { name: 'Save date' }));
    expect(await screen.findByText(/Vikram Nair can book until/)).toBeInTheDocument();
    expect(findUser('u-student-expired')).toMatchObject({ verification_status: 'APPROVED' });
  });

  it('revoking says bookings are cancelled and emailed, then revokes', async () => {
    setViewport(1440);
    const user = renderIdChecks('reception_admin');
    await reviewHeading('Riya Shah');
    await user.click(screen.getByRole('button', { name: /^Expiring soon/ }));
    expect(await reviewHeading('Farhan Qureshi')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Revoke access…' }));
    const sheet = screen.getByRole('alertdialog', { name: "Revoke Farhan's access?" });
    expect(
      within(sheet).getByText(/Every booking of theirs that hasn't ended yet is cancelled/),
    ).toBeInTheDocument();
    expect(within(sheet).getByText(/an email about the cancelled bookings/)).toBeInTheDocument();
    fireEvent.change(within(sheet).getByLabelText(/Reason Farhan will see/), {
      target: { value: 'You have graduated.' },
    });
    await user.click(within(sheet).getByRole('button', { name: 'Revoke access and tell Farhan' }));
    expect(
      await screen.findByText(
        "Farhan Qureshi's access was revoked. Their bookings were cancelled and we've emailed them why.",
      ),
    ).toBeInTheDocument();
    expect(findUser('u-expiring-1')).toMatchObject({ verification_status: 'REVOKED' });
  });

  it('Super admin can delete ID photos after a confirm that names the consequence', async () => {
    setViewport(1440);
    const user = renderIdChecks('super_admin');
    await reviewHeading('Riya Shah');
    await user.click(screen.getByRole('button', { name: /^Expiring soon/ }));
    expect(await reviewHeading('Farhan Qureshi')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Delete ID photos…' }));
    const sheet = screen.getByRole('alertdialog', { name: "Delete Farhan's ID photos?" });
    expect(within(sheet).getByText(/goes back to waiting/)).toHaveTextContent(
      'Farhan goes back to waiting: their access end date and photo consent are cleared, and they have to send new ID photos before booking again.',
    );
    expect(within(sheet).getByText(/hasn't ended yet is cancelled/)).toHaveTextContent(
      /Farhan gets an email about it\./,
    );
    await user.click(within(sheet).getByRole('button', { name: 'Delete photos and end access' }));
    expect(
      await screen.findByText(
        "Farhan Qureshi's ID photos were deleted. Their bookings were cancelled and we've emailed them.",
      ),
    ).toBeInTheDocument();
    expect(findUser('u-expiring-1')).toMatchObject({
      id_card_uploaded_at: null,
      onboarding_complete: false,
      verification_status: 'PENDING',
      verified_until: null,
      id_card_consent_at: null,
    });
  });

  it('deleting an expired student\'s photos keeps them expired (no "end access")', async () => {
    setViewport(1440);
    const user = renderIdChecks('super_admin');
    await reviewHeading('Riya Shah');
    await user.click(screen.getByRole('button', { name: /^Expired/ }));
    expect(await reviewHeading('Vikram Nair')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Delete ID photos…' }));
    const sheet = screen.getByRole('alertdialog', { name: "Delete Vikram's ID photos?" });
    expect(
      within(sheet).getByText(/Vikram stays expired and still can't book/),
    ).toBeInTheDocument();
    expect(within(sheet).queryByText(/goes back to waiting/)).not.toBeInTheDocument();
    expect(within(sheet).queryByText(/hasn't ended yet is cancelled/)).not.toBeInTheDocument();
    await user.click(within(sheet).getByRole('button', { name: 'Delete photos' }));
    expect(await screen.findByText("Vikram Nair's ID photos were deleted.")).toBeInTheDocument();
    expect(findUser('u-student-expired')).toMatchObject({
      verification_status: 'EXPIRED',
      id_card_uploaded_at: null,
    });
  });

  it('shows the empty state when nobody is waiting', async () => {
    for (const u of db.users)
      if (u.verification_status === 'PENDING') u.onboarding_complete = false;
    renderIdChecks();
    expect(await screen.findByText("No IDs waiting — you're all caught up")).toBeInTheDocument();
  });
});

describe('ID checks — the reject message', () => {
  it('does not count invisible characters towards the 5-character minimum', async () => {
    setViewport(1440);
    const user = renderIdChecks();
    expect(await reviewHeading('Riya Shah')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Reject…' }));
    const sheet = screen.getByRole('alertdialog', { name: 'Why are you rejecting it?' });
    await user.click(within(sheet).getByRole('radio', { name: 'Other — write a short message' }));
    fireEvent.change(within(sheet).getByLabelText(/Message for Riya/), {
      target: { value: '\u200b\u200c\u200d\u2060\u202e\u200b' },
    });
    await user.click(within(sheet).getByRole('button', { name: 'Reject and tell Riya' }));

    expect(
      within(sheet).getByText('Write a short message for Riya (5 to 300 characters).'),
    ).toBeInTheDocument();
    expect(findUser('u-riya')!.verification_status).toBe('PENDING');
  });
});
