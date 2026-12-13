import { describe, expect, it } from 'vitest';
import {
  dayLabel,
  daysBetween,
  lastActiveLabel,
  monthStart,
  serverToday,
  weekStart,
  whenLabel,
} from './dates';

// Fri 11 Dec 2026, 2:20 PM IST.
const NOW = Date.parse('2026-12-11T14:20:00+05:30');
// One minute before IST midnight.
const LATE = Date.parse('2026-12-11T23:59:00+05:30');

describe('daysBetween', () => {
  it('counts whole calendar days in either direction', () => {
    expect(daysBetween('2026-12-11', '2026-12-11')).toBe(0);
    expect(daysBetween('2026-12-11', '2026-12-12')).toBe(1);
    expect(daysBetween('2026-12-12', '2026-12-11')).toBe(-1);
    expect(daysBetween('2026-12-31', '2027-01-01')).toBe(1);
    expect(daysBetween('2028-02-28', '2028-03-01')).toBe(2);
  });
});

describe('dayLabel / whenLabel', () => {
  it('says Today / Yesterday / Tomorrow by the IST date, else a short date', () => {
    expect(dayLabel('2026-12-11', NOW)).toBe('Today');
    expect(dayLabel('2026-12-10', NOW)).toBe('Yesterday');
    expect(dayLabel('2026-12-12', NOW)).toBe('Tomorrow');
    expect(dayLabel('2026-12-13', NOW)).toBe('Sun 13 Dec');
    expect(dayLabel('2026-12-11T09:00:00+05:30', NOW)).toBe('Today');
    expect(whenLabel('2026-12-12T18:00:00+05:30', NOW)).toBe('Tomorrow, 6:00 PM');
  });

  it('uses IST midnight, not UTC: 00:10 IST is the next day even though UTC is the same day', () => {
    const justAfterMidnight = '2026-12-11T18:40:00Z'; // 12 Dec 00:10 IST
    expect(dayLabel(justAfterMidnight, NOW)).toBe('Tomorrow');
    expect(dayLabel(justAfterMidnight, LATE)).toBe('Tomorrow');
    expect(dayLabel(justAfterMidnight, Date.parse('2026-12-11T18:30:00Z'))).toBe('Today');
    expect(whenLabel('2026-12-11T18:29:00Z', LATE)).toBe('Today, 11:59 PM');
  });

  it('accepts a Date as "now"', () => {
    expect(dayLabel('2026-12-11', new Date(NOW))).toBe('Today');
  });
});

describe('lastActiveLabel', () => {
  it('says "Not signed in yet" without a timestamp', () => {
    expect(lastActiveLabel(null, NOW)).toBe('Not signed in yet');
  });

  it('says "Now" within 15 minutes either side (small clock skew)', () => {
    expect(lastActiveLabel('2026-12-11T14:06:00+05:30', NOW)).toBe('Now');
    expect(lastActiveLabel('2026-12-11T14:30:00+05:30', NOW)).toBe('Now');
    expect(lastActiveLabel('2026-12-11T14:05:00+05:30', NOW)).toBe('Today, 2:05 PM');
  });

  it('counts days back, then falls back to the date after a week', () => {
    expect(lastActiveLabel('2026-12-10T22:00:00+05:30', NOW)).toBe('Yesterday');
    expect(lastActiveLabel('2026-12-08T10:00:00+05:30', NOW)).toBe('3 days ago');
    expect(lastActiveLabel('2026-12-05T10:00:00+05:30', NOW)).toBe('6 days ago');
    expect(lastActiveLabel('2026-12-04T10:00:00+05:30', NOW)).toBe('Fri 4 Dec');
  });

  it('shows a future timestamp (device clock behind) as a date, not "-2 days ago"', () => {
    expect(lastActiveLabel('2026-12-13T10:00:00+05:30', NOW)).toBe('Sun 13 Dec');
  });
});

describe('monthStart / weekStart / serverToday', () => {
  it('finds the first of the month and the Monday of the week', () => {
    expect(monthStart('2026-12-11')).toBe('2026-12-01');
    expect(weekStart('2026-12-11')).toBe('2026-12-07'); // Friday → Monday
    expect(weekStart('2026-12-07')).toBe('2026-12-07'); // Monday stays
    expect(weekStart('2026-12-13')).toBe('2026-12-07'); // Sunday → previous Monday
    expect(weekStart('2027-01-01')).toBe('2026-12-28'); // across the year end
  });

  it("prefers the server's time over the device clock", () => {
    expect(serverToday('2026-12-11T18:30:00Z')).toBe('2026-12-12');
    // Falls back to the (frozen) device clock: Fri 11 Dec 2026 in the test setup.
    expect(serverToday(undefined)).toBe('2026-12-11');
  });
});
