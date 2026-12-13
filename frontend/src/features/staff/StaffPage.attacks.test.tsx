import { screen, within } from '@testing-library/react';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import { db, resetDb } from '@/mocks/db';
import { server } from '@/mocks/node';
import { renderApp } from '@/test/app';

beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
afterEach(() => {
  server.resetHandlers();
  server.events.removeAllListeners();
});
afterAll(() => server.close());
beforeEach(() => resetDb());

function posts() {
  const seen: Array<Record<string, unknown>> = [];
  server.events.on('request:start', async ({ request }) => {
    if (request.method === 'POST' && request.url.endsWith('/admin/staff')) {
      seen.push((await request.clone().json()) as Record<string, unknown>);
    }
  });
  return seen;
}

async function openAdd() {
  const app = renderApp('/admin/staff', { persona: 'super_admin' });
  await screen.findByText('Ravi Kumar');
  await app.user.click(screen.getByRole('button', { name: 'Add staff member' }));
  const dialog = await screen.findByRole('dialog', { name: 'Add staff member' });
  const email = within(dialog).getByLabelText(/Their AU email/);
  return { ...app, dialog, email };
}

describe('Add staff member — hostile emails', () => {
  it.each([
    'meera@gmail.com',
    'meera@ahduni.edu.in.evil.example',
    'meera@ahduni-edu.in',
    'meera@sub.ahduni.edu.in',
    'ahduni.edu.in',
  ])('refuses %s before sending anything', async (value) => {
    const seen = posts();
    const { user, dialog, email } = await openAdd();
    await user.type(email, value);
    await user.click(within(dialog).getByRole('button', { name: 'Add as View only' }));
    expect(
      within(dialog).getByText(
        "Use their @ahduni.edu.in email. Other Google accounts can't sign in.",
      ),
    ).toBeVisible();
    expect(seen).toEqual([]);
  });

  it('sends a trimmed, lower-cased email as View only by default, once on a double-click', async () => {
    const seen = posts();
    const { user, dialog, email } = await openAdd();
    await user.type(email, '  Meera.Coach@AHDUNI.EDU.IN  ');
    await user.dblClick(within(dialog).getByRole('button', { name: 'Add as View only' }));
    expect(await screen.findByText(/Added meera.coach@ahduni.edu.in as View only/)).toBeVisible();
    expect(seen).toEqual([{ email: 'meera.coach@ahduni.edu.in', role: 'view_only' }]);
    expect(db.users.filter((u) => u.email === 'meera.coach@ahduni.edu.in')).toHaveLength(1);
  });

  it('asks for an email when the field is blank', async () => {
    const { user, dialog } = await openAdd();
    await user.click(within(dialog).getByRole('button', { name: 'Add as View only' }));
    expect(within(dialog).getByText('Enter their AU email.')).toBeVisible();
  });
});
