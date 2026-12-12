import { configure, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it, vi } from 'vitest';
import { http, HttpResponse } from 'msw';
import { VIEW_ONLY_SENTENCE } from '@/auth/roles';
import { getStaffHome } from '@/lib/api/endpoints';
import { resetDb } from '@/mocks/db';
import { server } from '@/mocks/node';
import { PERSONAS, setPersonaId, type PersonaId } from '@/mocks/personas';
import { findUser, toMe } from '@/mocks/rules';
import { api } from '@/mocks/utils';
import { createTestQueryClient, makeSession, renderRoutes } from '@/test/utils';
import StaffHomePage from './StaffHomePage';

/* Mock backend at 2:20 PM: 7 IDs waiting, 3 PM games next, "Practice" block at 6 PM. */
// Multi-step flows against the mock backend; give them room when the whole suite runs in parallel.
vi.setConfig({ testTimeout: 20_000 });
configure({ asyncUtilTimeout: 4_000 });
beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
afterEach(() => server.resetHandlers());
afterAll(() => server.close());
beforeEach(() => resetDb());

function renderHome(persona: PersonaId) {
  setPersonaId(persona);
  const userId = PERSONAS.find((p) => p.id === persona)!.userId!;
  const me = toMe(findUser(userId)!);
  const user = userEvent.setup();
  const view = renderRoutes([{ path: '/admin', element: <StaffHomePage /> }], {
    initialPath: '/admin',
    session: makeSession(me),
    queryClient: createTestQueryClient(),
  });
  return { user, ...view };
}

const link = (name: string | RegExp) => screen.queryByRole('link', { name });

describe('Staff Home — "Needs you now" cards by role', () => {
  it('Super admin: IDs, games starting soon and upcoming blocks, each with one button', async () => {
    renderHome('super_admin');
    expect(
      await screen.findByRole('heading', { level: 1, name: 'Good afternoon, Sonia' }),
    ).toBeInTheDocument();
    expect(
      screen.getByRole('heading', { name: '7 students waiting for ID approval' }),
    ).toBeInTheDocument();
    expect(
      screen.getByText(/Oldest has waited 2 days\. Most take under a minute\./),
    ).toBeInTheDocument();
    expect(link('Start checking')).toHaveAttribute('href', '/admin/verifications');
    expect(
      screen.getByRole('heading', { name: /^3:00 PM games start in 40 min$/ }),
    ).toBeInTheDocument();
    expect(screen.getByText(/Mark anyone who doesn't turn up\./)).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: /closed for practice$/ })).toBeInTheDocument();
    expect(link('See blocks')).toHaveAttribute('href', '/admin/blocks');
    expect(screen.getByText('Players on court')).toBeInTheDocument();
    expect(screen.getByText('playing right now')).toBeInTheDocument();
    expect(screen.getByRole('heading', { name: 'Next hour' })).toBeInTheDocument();
  });

  it('Reception admin: the same layout, including the blocks card', async () => {
    renderHome('reception_admin');
    expect(await screen.findByText('Good afternoon, Ravi')).toBeInTheDocument();
    expect(link('Start checking')).toBeInTheDocument();
    expect(screen.getAllByRole('link', { name: 'Open Today' }).length).toBeGreaterThan(0);
    expect(link('See blocks')).toHaveAttribute('href', '/admin/blocks');
    expect(screen.getByRole('heading', { name: /closed for practice$/ })).toBeInTheDocument();
  });

  it('View only: no ID or block cards, no "mark" sentence, and the View only notice', async () => {
    renderHome('view_only');
    expect(await screen.findByText('Good afternoon, Amit')).toBeInTheDocument();
    expect(link('Start checking')).not.toBeInTheDocument();
    expect(link('See blocks')).not.toBeInTheDocument();
    expect(screen.getByRole('heading', { name: /games start in/ })).toBeInTheDocument();
    expect(screen.queryByText(/Mark anyone who doesn't turn up/)).not.toBeInTheDocument();
    expect(screen.getByText(VIEW_ONLY_SENTENCE)).toBeInTheDocument();
  });
});

describe('Staff Home — the blocks card follows block_courts, not the response', () => {
  /** What a Super admin's GET /admin/home returns: upcoming_blocks included. */
  async function superAdminSummary() {
    setPersonaId('super_admin');
    const summary = await getStaffHome();
    expect(summary.upcoming_blocks?.length).toBeGreaterThan(0);
    return summary;
  }

  it('View only never gets "See blocks", even if upcoming_blocks is in the response', async () => {
    const summaryForSuperAdmin = await superAdminSummary();
    server.use(http.get(api('/admin/home'), () => HttpResponse.json(summaryForSuperAdmin)));
    renderHome('view_only');
    expect(await screen.findByText('Good afternoon, Amit')).toBeInTheDocument();
    expect(link('See blocks')).not.toBeInTheDocument();
  });

  it('a Reception admin whose server permissions lack block_courts (before #174) gets no card', async () => {
    const summaryForSuperAdmin = await superAdminSummary();
    server.use(http.get(api('/admin/home'), () => HttpResponse.json(summaryForSuperAdmin)));
    setPersonaId('reception_admin');
    const me = {
      ...toMe(findUser('u-ravi')!),
      permissions: [
        'manage_bookings',
        'review_ids',
        'view_bookings',
        'view_dashboard',
        'view_history',
      ],
    };
    renderRoutes([{ path: '/admin', element: <StaffHomePage /> }], {
      initialPath: '/admin',
      session: makeSession(me),
      queryClient: createTestQueryClient(),
    });
    expect(await screen.findByText('Good afternoon, Ravi')).toBeInTheDocument();
    expect(link('Start checking')).toBeInTheDocument();
    expect(link('See blocks')).not.toBeInTheDocument();
  });
});

describe('Staff Home — "New here?" hint', () => {
  it('can be dismissed once and stays dismissed', async () => {
    const { user, unmount } = renderHome('reception_admin');
    expect(await screen.findByText('New here?')).toBeInTheDocument();
    expect(screen.getByText(/Start with "ID checks" each morning/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Dismiss' }));
    expect(screen.queryByText('New here?')).not.toBeInTheDocument();
    unmount();

    renderHome('reception_admin');
    expect(await screen.findByText('Good afternoon, Ravi')).toBeInTheDocument();
    expect(screen.queryByText('New here?')).not.toBeInTheDocument();
  });
});
