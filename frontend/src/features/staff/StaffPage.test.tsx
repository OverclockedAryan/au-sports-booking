import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import { db, resetDb } from '@/mocks/db';
import { server } from '@/mocks/node';
import { setPersonaId } from '@/mocks/personas';
import { ensureMockCsrfCookie } from '@/mocks/utils';
import { makeMe, makeSession, renderWithProviders } from '@/test/utils';
import StaffPage from './StaffPage';

beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
afterEach(() => server.resetHandlers());
afterAll(() => server.close());
beforeEach(() => {
  resetDb();
  ensureMockCsrfCookie();
  setPersonaId('super_admin');
});

function renderPage() {
  const me = makeMe({
    id: 'u-sonia',
    email: 'sonia.mehta@ahduni.edu.in',
    role: 'super_admin',
    full_name: 'Sonia Mehta',
  });
  return renderWithProviders(<StaffPage />, { session: makeSession(me) });
}

describe('StaffPage — Add staff member', () => {
  it('pre-selects View only, shows Reception admin can block courts, and repeats the choice on the button', async () => {
    const user = userEvent.setup();
    renderPage();
    await screen.findByText('Ravi Kumar');

    const blockRow = screen.getByRole('row', { name: /Block courts/ });
    const cells = within(blockRow).getAllByRole('cell');
    expect(cells[0]).toHaveTextContent('Can do');
    expect(cells[1]).toHaveTextContent('Can do');
    expect(cells[2]).toHaveTextContent('No');

    await user.click(screen.getByRole('button', { name: 'Add staff member' }));

    const dialog = await screen.findByRole('dialog', { name: 'Add staff member' });
    expect(within(dialog).getByRole('radio', { name: /View only/ })).toBeChecked();
    expect(within(dialog).getByRole('button', { name: 'Add as View only' })).toBeInTheDocument();
    expect(within(dialog).getByText(/and block courts\./)).toBeInTheDocument();
    expect(within(dialog).queryByText(/Can't block courts/)).not.toBeInTheDocument();

    await user.click(within(dialog).getByRole('radio', { name: /Reception admin/ }));
    expect(
      within(dialog).getByRole('button', { name: 'Add as Reception admin' }),
    ).toBeInTheDocument();
  });

  it('asks once more before granting Super admin', async () => {
    const user = userEvent.setup();
    renderPage();
    await screen.findByText('Ravi Kumar');
    await user.click(screen.getByRole('button', { name: 'Add staff member' }));
    const dialog = await screen.findByRole('dialog', { name: 'Add staff member' });

    await user.type(within(dialog).getByLabelText(/Their AU email/), 'meera.coach@ahduni.edu.in');
    await user.click(within(dialog).getByRole('radio', { name: /Super admin/ }));
    await user.click(within(dialog).getByRole('button', { name: 'Add as Super admin' }));

    const confirm = await screen.findByRole('alertdialog', {
      name: 'Make meera.coach@ahduni.edu.in a Super admin?',
    });
    expect(within(confirm).getByText(/booking rules, courts & spots/)).toBeInTheDocument();
    // Nothing is saved until they confirm.
    expect(db.users.some((u) => u.email === 'meera.coach@ahduni.edu.in')).toBe(false);

    await user.click(within(confirm).getByRole('button', { name: 'Yes, add as Super admin' }));
    expect(
      await screen.findByText(/Added meera.coach@ahduni.edu.in as Super admin/),
    ).toBeInTheDocument();
    expect(db.users.find((u) => u.email === 'meera.coach@ahduni.edu.in')?.role).toBe('super_admin');
  });

  it('shows ALREADY_STAFF and LAST_SUPER_ADMIN plainly', async () => {
    const user = userEvent.setup();
    renderPage();
    await screen.findByText('Ravi Kumar');
    await user.click(screen.getByRole('button', { name: 'Add staff member' }));
    const dialog = await screen.findByRole('dialog', { name: 'Add staff member' });
    await user.type(within(dialog).getByLabelText(/Their AU email/), 'ravi.kumar@ahduni.edu.in');
    await user.click(within(dialog).getByRole('button', { name: 'Add as View only' }));
    expect(
      await within(dialog).findByText('This person is already on the staff list.'),
    ).toBeInTheDocument();
    await user.click(within(dialog).getByRole('button', { name: 'Cancel' }));

    await user.click(screen.getByRole('button', { name: /Change role for Sonia Mehta/ }));
    const sheet = await screen.findByRole('dialog', { name: 'Change role for Sonia Mehta' });
    await user.click(within(sheet).getByRole('radio', { name: /View only/ }));
    await user.click(within(sheet).getByRole('button', { name: 'Change to View only' }));
    expect(
      await within(sheet).findByText(
        "You can't remove the last Super admin. Make someone else a Super admin first.",
      ),
    ).toBeInTheDocument();
  });
});
