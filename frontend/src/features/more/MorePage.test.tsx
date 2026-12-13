import { screen, within } from '@testing-library/react';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import { VIEW_ONLY_SENTENCE } from '@/auth/roles';
import { resetDb } from '@/mocks/db';
import { server } from '@/mocks/node';
import { renderApp } from '@/test/app';

beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
afterEach(() => server.resetHandlers());
afterAll(() => server.close());
beforeEach(() => resetDb());

const links = () =>
  within(screen.getByRole('navigation', { name: 'More pages' }))
    .getAllByRole('link')
    .map((a) => [a.querySelector('span span')?.textContent, a.getAttribute('href')]);

describe('More (AM10)', () => {
  it('Super admin sees every page with a one-line description', async () => {
    renderApp('/admin/more', { persona: 'super_admin' });
    await screen.findByRole('navigation', { name: 'More pages' });
    expect(links()).toEqual([
      ['History & export', '/admin/history'],
      ['Courts & spots', '/admin/venues'],
      ['Programmes', '/admin/programs'],
      ['Staff & roles', '/admin/staff'],
      ['Booking rules', '/admin/settings'],
      ['Activity log', '/admin/audit'],
      ['Help & how-to', '/admin/help'],
    ]);
    expect(screen.getByText('Who changed what, and when')).toBeInTheDocument();
    // ADR-012: programmes are only names; they no longer set how long access lasts.
    expect(screen.getByText('What students pick at sign-up')).toBeInTheDocument();
    expect(screen.queryByText(/Course length|ID expiry/)).not.toBeInTheDocument();
    expect(screen.getByText('Sonia Mehta')).toBeInTheDocument();
  });

  it.each(['reception_admin', 'view_only'] as const)(
    '%s sees only History and Help (others hidden, not disabled)',
    async (persona) => {
      renderApp('/admin/more', { persona });
      await screen.findByRole('navigation', { name: 'More pages' });
      expect(links()).toEqual([
        ['History & export', '/admin/history'],
        ['Help & how-to', '/admin/help'],
      ]);
      if (persona === 'view_only') {
        expect(screen.getAllByText(VIEW_ONLY_SENTENCE).length).toBeGreaterThan(0);
      }
    },
  );

  it('follows a link to the page', async () => {
    const { user, router } = renderApp('/admin/more', { persona: 'view_only' });
    await screen.findByRole('navigation', { name: 'More pages' });
    const nav = await screen.findByRole('navigation', { name: 'More pages' });
    await user.click(within(nav).getByRole('link', { name: /Help & how-to/ }));
    expect(router.state.location.pathname).toBe('/admin/help');
  });
});
