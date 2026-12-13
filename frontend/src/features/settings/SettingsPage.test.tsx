import { screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { http, HttpResponse } from 'msw';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import { db, resetDb } from '@/mocks/db';
import { server } from '@/mocks/node';
import { setPersonaId } from '@/mocks/personas';
import { api, ensureMockCsrfCookie } from '@/mocks/utils';
import { makeMe, makeSession, renderWithProviders } from '@/test/utils';
import SettingsPage, { HOURS_HELP } from './SettingsPage';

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
  return renderWithProviders(<SettingsPage />, { session: makeSession(me) });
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

  it('shows "Not set yet" and saves only the changed rules', async () => {
    const user = userEvent.setup();
    renderPage();
    const access = await screen.findByRole('combobox', { name: 'Approved access lasts' });
    expect(access).toHaveDisplayValue('Not set yet');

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
