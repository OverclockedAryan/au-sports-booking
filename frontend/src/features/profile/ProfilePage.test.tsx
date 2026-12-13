import { screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it, vi } from 'vitest';
import { queryKeys } from '@/lib/api/queryKeys';
import type { Quota, Sport } from '@/lib/api/types';
import { createTestQueryClient, makeMe, makeSession, renderRoutes } from '@/test/utils';
import { bookingRules } from './bookingRules';
import ProfilePage from './ProfilePage';

const SPORTS: Sport[] = [
  {
    id: 1,
    name: 'Badminton',
    is_active: true,
    daily_quota_override: null,
    slot_duration_override: null,
    venues: [
      { id: 1, sport_id: 1, name: 'Court 1', capacity: 4, is_active: true },
      { id: 2, sport_id: 1, name: 'Court 2', capacity: 4, is_active: true },
    ],
  },
  {
    id: 3,
    name: 'Tennis',
    is_active: true,
    daily_quota_override: null,
    slot_duration_override: 90,
    venues: [{ id: 7, sport_id: 3, name: 'Court 1', capacity: 1, is_active: true }],
  },
];

const quota = (limits: number[]): Quota => ({
  date: '2026-12-11',
  quota_scope: 'per_sport',
  sports: limits.map((limit, i) => ({
    sport_id: SPORTS[i].id,
    sport_name: SPORTS[i].name,
    used: 0,
    limit,
    remaining: limit,
  })),
  venues: [],
  max_courts_per_day: null,
  courts_used: 0,
});

const ME = makeMe({
  full_name: 'Aarav Patel',
  email: 'aarav.patel@ahduni.edu.in',
  program: { id: 1, name: 'BTech' },
  admission_year: 2024,
  verified_until: '2027-06-30',
  settings: {
    ...makeMe().settings,
    slot_duration_mins: 45,
    self_cancel_cutoff_mins: 20,
    no_show_after_mins: 15,
  },
});

describe('ProfilePage (S12)', () => {
  it('shows the ID check and the rules from the live settings', async () => {
    const user = userEvent.setup();
    const signOut = vi.fn(() => Promise.resolve());
    const queryClient = createTestQueryClient();
    queryClient.setQueryData(queryKeys.quota.byDate(), quota([2, 2]));
    queryClient.setQueryData(queryKeys.sports, SPORTS);
    renderRoutes([{ path: '/profile', element: <ProfilePage /> }], {
      initialPath: '/profile',
      session: makeSession(ME, { signOut }),
      queryClient,
    });

    expect(screen.getByRole('heading', { level: 1 })).toHaveTextContent('Aarav Patel');
    expect(screen.getByText('ID approved')).toBeInTheDocument();
    expect(screen.getByText('30 June 2027')).toBeInTheDocument();
    expect(screen.getByText('BTech · joined 2024')).toBeInTheDocument();
    // ADR-012: the same 6-month renewal for everyone, not the end of the programme.
    expect(
      screen.getByText(
        "Everyone renews their ID check every 6 months. We'll email you a reminder before yours ends.",
      ),
    ).toBeInTheDocument();

    const rules = within(screen.getByRole('region', { name: 'How booking works' }))
      .getAllByRole('listitem')
      .map((item) => item.textContent);
    expect(rules).toEqual([
      'Up to 2 bookings a day for each sport',
      'Each booking is 45 minutes (Tennis: 90 minutes)',
      'Cancel free up to 20 min before',
      'Arrive within 15 min of the start',
      'Badminton courts fit 4 players',
      'Tennis: you book the whole court',
      'Open 8:00 AM – 8:00 PM, book for today only',
    ]);

    await user.click(screen.getByRole('button', { name: 'Sign out' }));
    expect(signOut).toHaveBeenCalledOnce();
  });
});

describe('ProfilePage — renewal period from GET /me (ADR-012)', () => {
  function renderWithPeriod(months: unknown, verifiedUntil: string | null = '2027-06-30') {
    const queryClient = createTestQueryClient();
    queryClient.setQueryData(queryKeys.quota.byDate(), quota([2, 2]));
    queryClient.setQueryData(queryKeys.sports, SPORTS);
    const me = makeMe({
      verified_until: verifiedUntil,
      settings: { ...makeMe().settings, verification_validity_months: months as number },
    });
    return renderRoutes([{ path: '/profile', element: <ProfilePage /> }], {
      initialPath: '/profile',
      session: makeSession(me),
      queryClient,
    });
  }
  const card = () => within(screen.getByRole('region', { name: 'Your ID check' }));

  it.each([
    [12, 'every 12 months'],
    [1, 'every 1 month'],
    [60, 'every 60 months'],
  ])('follows Booking rules: %s -> "%s"', (months, words) => {
    renderWithPeriod(months);
    expect(
      card().getByText(
        `Everyone renews their ID check ${words}. We'll email you a reminder before yours ends.`,
      ),
    ).toBeInTheDocument();
  });

  it.each([
    ['missing', undefined],
    ['null', null],
    ['0', 0],
    ['61', 61],
    ['a float', 6.5],
    ['a string', '12'],
    ['huge', 1e12],
  ])('says 6 months when the period is %s', (_label, months) => {
    renderWithPeriod(months);
    expect(card().getByText(/Everyone renews their ID check every 6 months\./)).toBeInTheDocument();
  });

  it('leaves out the reminder when there is no end date', () => {
    renderWithPeriod(3, null);
    expect(card().getByText('Everyone renews their ID check every 3 months.')).toBeInTheDocument();
    expect(card().queryByText(/reminder/)).not.toBeInTheDocument();
  });
});

describe('bookingRules', () => {
  it('follows the switches and limits instead of fixed numbers', () => {
    const settings = {
      ...ME.settings,
      enable_self_cancellation: false,
      no_show_after_mins: 0,
      max_courts_per_day: 2,
      advance_booking_days: 3,
      quota_scope: 'per_court' as const,
    };
    const texts = bookingRules({ settings, quota: quota([1, 3]) }).map((rule) => rule.text);
    expect(texts).toEqual([
      'Bookings a day on each court: Badminton 1, Tennis 3',
      'Up to 2 different courts a day',
      'Each booking is 45 minutes',
      'To cancel a booking, ask the sports office',
      'Arrive by the start time',
      'Open 8:00 AM – 8:00 PM, book up to 3 days ahead',
    ]);
  });
});
