import { screen, within } from '@testing-library/react';
import { describe, expect, it } from 'vitest';
import { queryKeys } from '@/lib/api/queryKeys';
import type { StaffHomeSummary, StaffRole } from '@/lib/api/types';
import { createTestQueryClient, makeMe, makeSession, renderRoutes } from '@/test/utils';
import { StaffLayout } from './StaffLayout';

const SUMMARY: StaffHomeSummary = {
  ids_waiting: 7,
  starting_soon: [],
  today: { bookings_today: 0, players_on_court_now: 0, no_shows_today: 0, spots_free_today: 0 },
  server_time: '2026-12-11T14:20:00+05:30',
};

function renderAs(role: StaffRole) {
  const queryClient = createTestQueryClient();
  queryClient.setQueryData(queryKeys.admin.home, SUMMARY);
  // makeMe gives staff the server's permission list for the role (as GET /me does).
  const me = makeMe({ role, full_name: 'Sonia Mehta', verified_until: null });
  renderRoutes(
    [
      {
        path: '/admin',
        element: <StaffLayout />,
        children: [{ index: true, element: <p>Home page</p> }],
      },
    ],
    { initialPath: '/admin', session: makeSession(me), queryClient },
  );
}

/** The visible label of a nav link (drops the decorative badge and screen-reader-only extras). */
function label(link: HTMLElement): string {
  const copy = link.cloneNode(true) as HTMLElement;
  copy.querySelectorAll('[aria-hidden="true"], .sr-only').forEach((node) => node.remove());
  return copy.textContent?.trim() ?? '';
}

const sidebarLabels = () =>
  within(screen.getByRole('navigation', { name: 'Staff' }))
    .getAllByRole('link')
    .map(label);

const tabLabels = () =>
  within(screen.getByRole('navigation', { name: 'Staff tabs' }))
    .getAllByRole('link')
    .map(label);

describe('StaffLayout navigation by role (hidden, not disabled)', () => {
  it('Super admin sees everything', () => {
    renderAs('super_admin');
    expect(sidebarLabels()).toEqual([
      'Home',
      'Today',
      'ID checks',
      'Block courts',
      'History & export',
      'Courts & spots',
      'Programmes',
      'Staff & roles',
      'Booking rules',
      'Activity log',
    ]);
    expect(tabLabels()).toEqual(['Home', 'Today', 'IDs', 'Block', 'More']);
    expect(screen.getAllByText('Super admin').length).toBeGreaterThan(0);
  });

  it('Reception admin has Block courts but no settings, staff or activity log', () => {
    renderAs('reception_admin');
    expect(sidebarLabels()).toEqual([
      'Home',
      'Today',
      'ID checks',
      'Block courts',
      'History & export',
    ]);
    expect(tabLabels()).toEqual(['Home', 'Today', 'IDs', 'Block', 'More']);
    expect(screen.getByRole('link', { name: /Block courts/ })).toBeInTheDocument();
    expect(screen.queryByRole('link', { name: /Booking rules/ })).not.toBeInTheDocument();
  });

  it('View only sees Home, Today and History plus the view-only notice', () => {
    renderAs('view_only');
    expect(sidebarLabels()).toEqual(['Home', 'Today', 'History & export']);
    expect(tabLabels()).toEqual(['Home', 'Today', 'History', 'More']);
    expect(screen.queryByRole('link', { name: /ID checks/ })).not.toBeInTheDocument();
    expect(
      screen.getByText("View only — you can view bookings and reports but can't make changes."),
    ).toBeInTheDocument();
  });

  it('shows the IDs-waiting badge (with words for screen readers) to ID approvers', () => {
    renderAs('reception_admin');
    expect(screen.getByRole('link', { name: 'ID checks, 7 waiting' })).toBeInTheDocument();
    expect(screen.getByRole('link', { name: 'IDs, 7 waiting' })).toBeInTheDocument();
  });

  it('always offers Help & how-to and Sign out', () => {
    renderAs('view_only');
    expect(screen.getByRole('link', { name: 'Help & how-to' })).toBeInTheDocument();
    expect(screen.getAllByRole('button', { name: 'Sign out' }).length).toBeGreaterThan(0);
  });
});

describe('StaffLayout with server permissions from GET /me', () => {
  function renderWithPermissions(permissions: string[]) {
    const queryClient = createTestQueryClient();
    queryClient.setQueryData(queryKeys.admin.home, SUMMARY);
    const me = makeMe({
      role: 'reception_admin',
      verified_until: null,
      permissions,
    });
    renderRoutes(
      [
        {
          path: '/admin',
          element: <StaffLayout />,
          children: [{ index: true, element: <p>Home page</p> }],
        },
      ],
      { initialPath: '/admin', session: makeSession(me), queryClient },
    );
  }

  it('shows Block courts and the Block tab when server permissions include block_courts', () => {
    renderWithPermissions([
      'view_dashboard',
      'view_bookings',
      'manage_bookings',
      'review_ids',
      'block_courts',
      'view_history',
    ]);
    expect(sidebarLabels()).toEqual([
      'Home',
      'Today',
      'ID checks',
      'Block courts',
      'History & export',
    ]);
    expect(tabLabels()).toEqual(['Home', 'Today', 'IDs', 'Block', 'More']);
    expect(screen.getByRole('link', { name: /Block courts/ })).toBeInTheDocument();
  });

  it('hides ID checks when the server says the Reception admin is not an ID approver', () => {
    renderWithPermissions(['view_dashboard', 'view_bookings', 'manage_bookings', 'view_history']);
    expect(sidebarLabels()).toEqual(['Home', 'Today', 'History & export']);
    expect(tabLabels()).toEqual(['Home', 'Today', 'More']);
  });

  it('keeps Block courts visible when ID checks are removed but block_courts is granted', () => {
    renderWithPermissions([
      'view_dashboard',
      'view_bookings',
      'manage_bookings',
      'block_courts',
      'view_history',
    ]);
    expect(sidebarLabels()).toEqual(['Home', 'Today', 'Block courts', 'History & export']);
    expect(tabLabels()).toEqual(['Home', 'Today', 'Block', 'More']);
  });
});
