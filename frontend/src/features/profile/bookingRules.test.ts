import { describe, expect, it } from 'vitest';
import type { PublicSettings, Quota, Sport } from '@/lib/api/types';
import { makeMe } from '@/test/utils';
import { bookingRules } from './bookingRules';

const SETTINGS: PublicSettings = makeMe().settings;

function quota(limits: Array<[string, number]>, scope: Quota['quota_scope'] = 'per_sport'): Quota {
  return {
    date: '2026-12-11',
    quota_scope: scope,
    sports: limits.map(([name, limit], i) => ({
      sport_id: i + 1,
      sport_name: name,
      used: 0,
      limit,
      remaining: limit,
    })),
    venues: [],
    max_courts_per_day: null,
    courts_used: 0,
  };
}

function sport(
  id: number,
  name: string,
  capacities: number[],
  duration: number | null = null,
): Sport {
  return {
    id,
    name,
    is_active: true,
    daily_quota_override: null,
    slot_duration_override: duration,
    venues: capacities.map((capacity, i) => ({
      id: id * 10 + i,
      sport_id: id,
      name: `Court ${i + 1}`,
      capacity,
      is_active: true,
    })),
  };
}

const texts = (...args: Parameters<typeof bookingRules>) =>
  bookingRules(...args).map((r) => r.text);

describe('bookingRules (S12, built from live settings)', () => {
  it('writes the default rules in plain words', () => {
    expect(
      texts({
        settings: SETTINGS,
        quota: quota([['Badminton', 1]]),
        sports: [sport(1, 'Badminton', [4, 4]), sport(2, 'Squash', [1])],
      }),
    ).toEqual([
      'Up to 1 booking a day',
      'Each booking is 60 minutes',
      'Cancel free up to 30 min before',
      'Arrive within 10 min of the start',
      'Badminton courts fit 4 players',
      'Squash: you book the whole court',
      'Open 8:00 AM – 8:00 PM, book for today only',
    ]);
  });

  it('follows every setting: per-court quota, court limit, overrides, cancel off, ahead days', () => {
    const rules = texts({
      settings: {
        ...SETTINGS,
        quota_scope: 'per_court',
        max_courts_per_day: 2,
        enable_self_cancellation: false,
        no_show_after_mins: 0,
        advance_booking_days: 1,
        opening_time: '06:30',
        closing_time: '22:15',
      },
      quota: quota(
        [
          ['Badminton', 2],
          ['Squash', 2],
        ],
        'per_court',
      ),
      sports: [sport(1, 'Badminton', [4, 2], 90), sport(2, 'Squash', [])],
    });
    expect(rules).toEqual([
      'Up to 2 bookings a day on each court',
      'Up to 2 different courts a day',
      'Each booking is 60 minutes (Badminton: 90 minutes)',
      'To cancel a booking, ask the sports office',
      'Arrive by the start time',
      'Badminton courts fit up to 4 players',
      'Open 6:30 AM – 10:15 PM, book up to 1 day ahead',
    ]);
  });

  it('lists different limits per sport, and says "any time before" for a 0 cutoff', () => {
    const rules = texts({
      settings: { ...SETTINGS, self_cancel_cutoff_mins: 0, advance_booking_days: 7 },
      quota: quota([
        ['Badminton', 1],
        ['Table tennis', 3],
      ]),
    });
    expect(rules).toContain('Bookings a day: Badminton 1, Table tennis 3');
    expect(rules).toContain('Cancel free any time before the start');
    expect(rules).toContain('Open 8:00 AM – 8:00 PM, book up to 7 days ahead');
    expect(
      texts({
        settings: SETTINGS,
        quota: quota([
          ['Badminton', 2],
          ['Squash', 2],
        ]),
      })[0],
    ).toBe('Up to 2 bookings a day for each sport');
  });

  it('leaves out the quota line until the quota has loaded, and keeps keys unique', () => {
    const rules = bookingRules({
      settings: SETTINGS,
      sports: [sport(1, 'A', [4]), sport(2, 'B', [4]), sport(3, 'C', [1])],
    });
    expect(rules.some((r) => r.id === 'quota')).toBe(false);
    expect(new Set(rules.map((r) => r.key)).size).toBe(rules.length);
  });
});
