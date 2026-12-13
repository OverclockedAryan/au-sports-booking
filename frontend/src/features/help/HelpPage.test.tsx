import { screen } from '@testing-library/react';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import { resetDb } from '@/mocks/db';
import { server } from '@/mocks/node';
import { renderApp } from '@/test/app';

beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
afterEach(() => server.resetHandlers());
afterAll(() => server.close());
beforeEach(() => resetDb());

const guideTitles = () =>
  Array.from(document.querySelectorAll('summary')).map((s) =>
    s.textContent?.replace('2 min', '').trim(),
  );

describe('Help & how-to: only guides the role can use', () => {
  it.each([
    [
      'super_admin',
      [
        'Check a student’s ID',
        'See who is playing and mark no-shows',
        'Close courts for practice, events or repairs',
        'Change how many players fit on a court',
        'Add a staff member',
        'Download the booking history',
      ],
    ],
    [
      'reception_admin',
      [
        'Check a student’s ID',
        'See who is playing and mark no-shows',
        'Close courts for practice, events or repairs',
        'Download the booking history',
      ],
    ],
    ['view_only', ['See who is playing and mark no-shows', 'Download the booking history']],
  ] as const)('%s', async (persona, titles) => {
    renderApp('/admin/help', { persona });
    await screen.findByRole('heading', { level: 1, name: 'Help & how-to' });
    expect(guideTitles()).toEqual(titles);
  });

  it('uses native disclosure widgets, closed until opened', async () => {
    renderApp('/admin/help', { persona: 'view_only' });
    await screen.findByRole('heading', { level: 1, name: 'Help & how-to' });
    const details = Array.from(document.querySelectorAll('details'));
    expect(details).toHaveLength(2);
    expect(details.every((d) => !d.open)).toBe(true);
    expect(screen.getByText('Still stuck? Ask a Super admin in the sports office.')).toBeVisible();
  });
});
