import { screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import { queryKeys } from '@/lib/api/queryKeys';
import { db, resetDb } from '@/mocks/db';
import { server } from '@/mocks/node';
import { setPersonaId } from '@/mocks/personas';
import { api, ensureMockCsrfCookie } from '@/mocks/utils';
import { createTestQueryClient, makeMe, makeSession, renderWithProviders } from '@/test/utils';
import SettingsPage, { HOURS_HELP, RENEWAL_HELP } from './SettingsPage';

beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
afterEach(() => server.resetHandlers());
afterAll(() => server.close());
beforeEach(() => {
  resetDb();
  ensureMockCsrfCookie();
  setPersonaId('super_admin');
});

function renderPage(queryClient = createTestQueryClient()) {
  const me = makeMe({ id: 'u-sonia', role: 'super_admin', full_name: 'Sonia Mehta' });
  return renderWithProviders(<SettingsPage />, { session: makeSession(me), queryClient });
}

const saveBar = () => screen.queryByRole('region', { name: 'Unsaved changes' });

describe('SettingsPage — Booking rules', () => {
  it('says under the opening hours that a change counts from when it is saved', async () => {
    renderPage();
    expect(await screen.findByText(HOURS_HELP)).toBeInTheDocument();
    expect(HOURS_HELP).toMatch(/from the moment you save/);
  });

  it('shows the save bar only when something changed', async () => {
    const user = userEvent.setup();
    renderPage();
    const length = await screen.findByRole('combobox', { name: 'Each booking lasts' });
    expect(saveBar()).not.toBeInTheDocument();

    await user.selectOptions(length, '90');
    expect(saveBar()).toHaveTextContent('You changed 1 rule');

    // Changing it back means nothing changed.
    await user.selectOptions(length, '60');
    expect(saveBar()).not.toBeInTheDocument();

    await user.selectOptions(length, '90');
    await user.selectOptions(screen.getByRole('combobox', { name: /No-show can be marked/ }), '15');
    expect(saveBar()).toHaveTextContent('You changed 2 rules');
    await user.click(screen.getByRole('button', { name: 'Discard' }));
    expect(saveBar()).not.toBeInTheDocument();
    expect(length).toHaveValue('60');
  });

  it('shows the 6-month renewal and saves only the changed rules', async () => {
    const user = userEvent.setup();
    renderPage();
    const access = await screen.findByRole('combobox', { name: 'Approved access lasts' });
    expect(access).toHaveDisplayValue('6 months');
    expect(screen.getByText(RENEWAL_HELP)).toBeInTheDocument();
    // ADR-012: no "Not set yet" choice and no programme / academic-year end date.
    expect(screen.queryByRole('option', { name: 'Not set yet' })).not.toBeInTheDocument();
    expect(screen.queryByText(/academic year/i)).not.toBeInTheDocument();
    expect(screen.queryByRole('combobox', { name: /Academic year/ })).not.toBeInTheDocument();

    await user.selectOptions(access, '12');
    await user.click(screen.getByRole('button', { name: 'Save changes' }));
    expect(await screen.findByText(/Booking rules saved/)).toBeInTheDocument();
    expect(saveBar()).not.toBeInTheDocument();
    expect(db.settings.verification_validity_months).toBe(12);
    expect(db.audit[0].details.after).toEqual({ verification_validity_months: 12 });
  });

  it('reads the saved rules and warnings from the nested PATCH response', async () => {
    // The real API (#69): { settings, warnings }; the page must not cache the wrapper itself.
    server.use(
      http.patch(api('/admin/settings'), () =>
        HttpResponse.json({
          settings: { ...db.settings, slot_duration_mins: 90 },
          warnings: ['3 bookings later today keep their original times.'],
        }),
      ),
    );
    const user = userEvent.setup();
    renderPage();
    const length = await screen.findByRole('combobox', { name: 'Each booking lasts' });

    await user.selectOptions(length, '90');
    await user.click(screen.getByRole('button', { name: 'Save changes' }));

    expect(
      await screen.findByText('3 bookings later today keep their original times.'),
    ).toBeInTheDocument();
    expect(screen.getByRole('combobox', { name: 'Each booking lasts' })).toHaveValue('90');
    expect(screen.getByRole('combobox', { name: /No-show can be marked/ })).toBeInTheDocument();
    expect(saveBar()).not.toBeInTheDocument();
  });

  it('shows the API validation error plainly', async () => {
    const user = userEvent.setup();
    renderPage();
    const noShow = await screen.findByRole('combobox', { name: /No-show can be marked/ });
    await user.selectOptions(screen.getByRole('combobox', { name: 'Each booking lasts' }), '30');
    await user.selectOptions(noShow, '30');
    await user.click(screen.getByRole('button', { name: 'Save changes' }));
    expect(
      await screen.findByText('A no-show must be markable before the booking ends.'),
    ).toBeInTheDocument();
    expect(saveBar()).toBeInTheDocument();
  });
});

describe('SettingsPage — "Approved access lasts" (ADR-012, 1 to 60 months)', () => {
  const access = () => screen.findByRole('combobox', { name: 'Approved access lasts' });
  const optionLabels = (select: HTMLElement) =>
    within(select)
      .getAllByRole('option')
      .map((o) => [o.getAttribute('value'), o.textContent]);

  it('offers whole months inside 1-60 only, and nothing empty', async () => {
    renderPage();
    const select = await access();
    expect(optionLabels(select)).toEqual([
      ['3', '3 months'],
      ['6', '6 months'],
      ['9', '9 months'],
      ['12', '12 months'],
      ['18', '18 months'],
      ['24', '24 months'],
    ]);
  });

  it.each([
    [1, '1 month'],
    [7, '7 months'],
    [60, '60 months'],
  ])('keeps an unusual saved value (%s) selectable and in order: "%s"', async (months, label) => {
    db.settings.verification_validity_months = months;
    renderPage();
    const select = await access();
    expect(select).toHaveDisplayValue(label);
    const values = optionLabels(select).map(([value]) => Number(value));
    expect(values).toEqual([...values].sort((a, b) => a - b));
    expect(values).toContain(months);
  });

  it('saves the period as a number and refetches /me, so student copy follows', async () => {
    const queryClient = createTestQueryClient();
    queryClient.setQueryData(queryKeys.me, makeMe());
    const user = userEvent.setup();
    renderPage(queryClient);
    await user.selectOptions(await access(), '3');
    await user.click(screen.getByRole('button', { name: 'Save changes' }));
    expect(await screen.findByText(/Booking rules saved/)).toBeInTheDocument();
    expect(db.settings.verification_validity_months).toBe(3);
    expect(typeof db.settings.verification_validity_months).toBe('number');
    await waitFor(() => expect(queryClient.getQueryState(queryKeys.me)?.isInvalidated).toBe(true));
  });

  it.each([
    ['null', null],
    ['0', 0],
    ['a string', '6'],
  ])(
    'a saved period that breaks the contract (%s) does not break the page or get re-sent',
    async (_label, months) => {
      db.settings.verification_validity_months = months as number;
      const bodies: unknown[] = [];
      server.events.on('request:start', ({ request }) => {
        if (request.method === 'PATCH')
          void request
            .clone()
            .json()
            .then((b) => bodies.push(b));
      });
      const user = userEvent.setup();
      renderPage();
      await access();
      const length = screen.getByRole('combobox', { name: 'Each booking lasts' });
      await user.selectOptions(length, '90');
      await user.click(screen.getByRole('button', { name: 'Save changes' }));
      // Only the changed rule is sent, so the bad stored value is not echoed back.
      expect(
        await screen.findByText(/Booking rules saved|Approved access must last 1 to 60 months/),
      ).toBeInTheDocument();
      expect(bodies).toEqual([{ slot_duration_mins: 90 }]);
      server.events.removeAllListeners();
    },
  );

  it('a double click on "Save changes" sends one PATCH and shows one toast', async () => {
    let patches = 0;
    server.events.on('request:start', ({ request }) => {
      if (request.method === 'PATCH' && request.url.endsWith('/admin/settings')) patches += 1;
    });
    const user = userEvent.setup();
    renderPage();
    await user.selectOptions(await access(), '12');
    // The button turns busy (disabled) after the first click, before the second one lands.
    await user.dblClick(screen.getByRole('button', { name: 'Save changes' }));
    expect(await screen.findByText(/Booking rules saved/)).toBeInTheDocument();
    expect(patches).toBe(1);
    server.events.removeAllListeners();
  });
});
