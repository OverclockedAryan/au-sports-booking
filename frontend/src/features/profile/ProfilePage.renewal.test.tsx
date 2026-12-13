import { screen, within } from '@testing-library/react';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import { getMe } from '@/lib/api/endpoints';
import { db, resetDb } from '@/mocks/db';
import { server } from '@/mocks/node';
import { setPersonaId } from '@/mocks/personas';
import { renderApp } from '@/test/app';

/*
 * ADR-012 through the whole app and the mock backend: the student copy follows the Booking rules
 * value that GET /me sends in `settings.verification_validity_months`.
 */
beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
afterEach(() => server.resetHandlers());
afterAll(() => server.close());
beforeEach(() => resetDb());

describe('renewal period on student screens', () => {
  it('GET /me sends verification_validity_months in settings', async () => {
    setPersonaId('student_approved');
    db.settings.verification_validity_months = 9;
    const me = (await getMe())!;
    expect(me.settings.verification_validity_months).toBe(9);
    // Still only the public keys: nothing staff-only leaks into a student's /me.
    expect(me.settings).not.toHaveProperty('id_approver_roles');
    expect(me.settings).not.toHaveProperty('expiry_reminder_days');
  });

  it('Profile says the period a Super admin set on Booking rules', async () => {
    db.settings.verification_validity_months = 9;
    renderApp('/profile', { persona: 'student_approved' });
    const card = within(await screen.findByRole('region', { name: 'Your ID check' }));
    expect(card.getByText(/Everyone renews their ID check every 9 months\./)).toBeVisible();
  });

  it('Access ended says "every 1 month" for a one-month period', async () => {
    db.settings.verification_validity_months = 1;
    renderApp('/reverify', { persona: 'student_expired' });
    expect(
      await screen.findByText(/Everyone renews their ID check every 1 month, so courts stay/),
    ).toBeVisible();
  });
});
