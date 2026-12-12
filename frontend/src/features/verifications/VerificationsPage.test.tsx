import { configure, fireEvent, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { addDays } from '@/lib/time';
import { mockToday } from '@/mocks/clock';
import { db, resetDb } from '@/mocks/db';
import { server } from '@/mocks/node';
import { PERSONAS, setPersonaId, type PersonaId } from '@/mocks/personas';
import { findUser, toMe } from '@/mocks/rules';
import { ensureMockCsrfCookie } from '@/mocks/utils';
import { createTestQueryClient, makeSession, renderRoutes } from '@/test/utils';
import VerificationsPage from './VerificationsPage';

/*
 * Mock backend: 7 students waiting, oldest first (Riya Shah 49 h, Meera Vora 30 h, Diya Joshi …).
 * Expiry rules are "Not set yet", so approving needs a date.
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
    expect(screen.getByText('1 of 7')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Waiting\s*7/ })).toHaveAttribute(
      'aria-pressed',
      'true',
    );

    await user.click(screen.getByRole('button', { name: 'Reject…' }));
    const sheet = screen.getByRole('alertdialog', { name: 'Why are you rejecting it?' });
    expect(
      within(sheet).getByText(
        /Riya will see: “Your photo is blurry or too dark\. Please retake it in good light/,
      ),
    ).toBeInTheDocument();

    await user.click(within(sheet).getByRole('radio', { name: "Name doesn't match" }));
    expect(
      within(sheet).getByText(
        /Riya will see: “The name on the card doesn't match the name on your account/,
      ),
    ).toBeInTheDocument();

    await user.click(within(sheet).getByRole('radio', { name: 'Other — write a short message' }));
    expect(within(sheet).getByText(/Riya will see:/)).toHaveTextContent(
      'Riya will see: your message',
    );
    await user.click(within(sheet).getByRole('button', { name: 'Reject and tell Riya' }));
    expect(within(sheet).getByText('Write a short message for Riya.')).toBeInTheDocument();
    fireEvent.change(within(sheet).getByLabelText(/Message for Riya/), {
      target: { value: 'Please send both sides of the card.' },
    });
    expect(
      within(sheet).getByText('Riya will see: “Please send both sides of the card.”'),
    ).toBeInTheDocument();
    await user.click(within(sheet).getByRole('button', { name: 'Reject and tell Riya' }));

    expect(
      await screen.findByText("We've told Riya why their photos weren't accepted."),
    ).toBeInTheDocument();
    expect(findUser('u-riya')).toMatchObject({
      verification_status: 'REVOKED',
      rejection_reason: 'Please send both sides of the card.',
    });
    expect(await reviewHeading('Meera Vora')).toBeInTheDocument();
  });

  it('keyboard: A asks for an end date while none is set, then approves and opens the next', async () => {
    setViewport(1440);
    const user = renderIdChecks();
    expect(await reviewHeading('Riya Shah')).toBeInTheDocument();
    expect(screen.getByText('Not set yet')).toBeInTheDocument();

    await user.keyboard('a');
    expect(
      screen.getByText('Pick the date until which this student can book.'),
    ).toBeInTheDocument();
    const until = addDays(mockToday(), 180);
    fireEvent.change(screen.getByLabelText(/Access lasts until/), { target: { value: until } });
    (document.activeElement as HTMLElement).blur();
    await user.keyboard('a');

    expect(await screen.findByText("Riya Shah approved. We've emailed them.")).toBeInTheDocument();
    expect(findUser('u-riya')).toMatchObject({
      verification_status: 'APPROVED',
      verified_until: until,
    });
    expect(await reviewHeading('Meera Vora')).toBeInTheDocument();

    await user.keyboard('{ArrowRight}');
    expect(await reviewHeading('Diya Joshi')).toBeInTheDocument();
  });
});

describe('ID checks — approve several at once (AM06)', () => {
  it('puts the exact count on the button and approves only the ticked students', async () => {
    setViewport(1440);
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

    const approve = screen.getByRole('button', { name: 'Approve 3 students' });
    await user.click(approve);
    expect(screen.getByText('Pick the last day these students can book.')).toBeInTheDocument();
    const until = addDays(mockToday(), 120);
    fireEvent.change(screen.getByLabelText(/Access lasts until/), { target: { value: until } });
    await user.click(approve);

    expect(await screen.findByText("3 students approved. We've emailed them.")).toBeInTheDocument();
    const approved = db.users.filter(
      (u) => u.verification_status === 'APPROVED' && u.verified_until === until,
    );
    expect(approved.map((u) => u.id).sort()).toEqual(['u-aarav', 'u-meera', 'u-riya']);
    await waitFor(() => expect(screen.getByText('1 of 4')).toBeInTheDocument());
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
