import { afterEach, describe, expect, it, vi } from 'vitest';
import {
  addDays,
  addMinutes,
  addMonths,
  formatDate,
  formatDayHeading,
  formatLongDate,
  formatShortDate,
  formatTime,
  formatTimeRange,
  formatTimeShort,
  hhmmToMinutes,
  istDateTime,
  istWeekday,
  minutesBetween,
  minutesToHhmm,
  toIstDateString,
  toIstTimeString,
} from './time';

/*
 * IST is UTC+05:30 with no daylight saving. The interesting edges are the instants where the UTC
 * date and the IST date differ (18:30–23:59 UTC is already "tomorrow" in IST).
 */
describe('toIstDateString / toIstTimeString', () => {
  it('reads an offset timestamp as IST wall-clock fields', () => {
    expect(toIstDateString('2026-12-11T14:00:00+05:30')).toBe('2026-12-11');
    expect(toIstTimeString('2026-12-11T14:00:00+05:30')).toBe('14:00');
  });

  it('rolls over at IST midnight, not UTC midnight', () => {
    // 23:59 IST = 18:29 UTC, same day.
    expect(toIstDateString('2026-12-11T18:29:00Z')).toBe('2026-12-11');
    expect(toIstTimeString('2026-12-11T18:29:00Z')).toBe('23:59');
    // 00:00 IST = 18:30 UTC of the previous UTC day.
    expect(toIstDateString('2026-12-11T18:30:00Z')).toBe('2026-12-12');
    expect(toIstTimeString('2026-12-11T18:30:00Z')).toBe('00:00');
    // 05:29 IST is still the previous UTC date.
    expect(toIstDateString('2026-12-11T23:59:59Z')).toBe('2026-12-12');
  });

  it('crosses month, year and leap-day boundaries in IST', () => {
    expect(toIstDateString('2026-12-31T18:30:00Z')).toBe('2027-01-01');
    expect(toIstDateString('2028-02-28T18:30:00Z')).toBe('2028-02-29');
    expect(toIstDateString('2027-02-28T18:30:00Z')).toBe('2027-03-01');
  });

  it('accepts numbers and Date objects, and defaults to the (frozen) device clock', () => {
    const instant = Date.parse('2026-12-12T00:00:00+05:30');
    expect(toIstDateString(instant)).toBe('2026-12-12');
    expect(toIstDateString(new Date(instant))).toBe('2026-12-12');
    vi.useFakeTimers({ toFake: ['Date'] });
    vi.setSystemTime(new Date('2026-12-12T18:29:59Z'));
    expect(toIstDateString()).toBe('2026-12-12');
    vi.setSystemTime(new Date('2026-12-12T18:30:00Z'));
    expect(toIstDateString()).toBe('2026-12-13');
    vi.useRealTimers();
  });

  it('ignores the device time zone (TZ is never used)', () => {
    // A timestamp written in another offset still lands on the IST day.
    expect(toIstDateString('2026-12-11T20:00:00-08:00')).toBe('2026-12-12');
    expect(toIstTimeString('2026-12-11T20:00:00-08:00')).toBe('09:30');
  });
});

describe('istWeekday', () => {
  it('uses 0 = Monday … 6 = Sunday in IST', () => {
    // Fri 11 Dec 2026.
    expect(istWeekday('2026-12-11T12:00:00+05:30')).toBe(4);
    // Sunday 23:59 IST is still Sunday; one minute later it is Monday.
    expect(istWeekday('2026-12-13T23:59:00+05:30')).toBe(6);
    expect(istWeekday('2026-12-14T00:00:00+05:30')).toBe(0);
    // 20:00 UTC Sunday is already Monday in IST.
    expect(istWeekday('2026-12-13T20:00:00Z')).toBe(0);
  });
});

describe('istDateTime', () => {
  it('builds an ISO timestamp with the +05:30 offset', () => {
    expect(istDateTime('2026-12-11', '14:00')).toBe('2026-12-11T14:00:00+05:30');
    expect(istDateTime('2026-12-11', '14:00:30')).toBe('2026-12-11T14:00:30+05:30');
    expect(Date.parse(istDateTime('2026-12-12', '00:00'))).toBe(Date.parse('2026-12-11T18:30:00Z'));
  });
});

describe('addDays / addMinutes / minutesBetween', () => {
  it('adds whole days across month and year ends', () => {
    expect(addDays('2026-12-31', 1)).toBe('2027-01-01');
    expect(addDays('2027-03-01', -1)).toBe('2027-02-28');
    expect(addDays('2028-03-01', -1)).toBe('2028-02-29');
    expect(addDays('2026-12-11', 0)).toBe('2026-12-11');
    expect(addDays('2026-12-11', 365)).toBe('2027-12-11');
  });

  it('adds minutes to an instant and measures whole minutes between two', () => {
    expect(addMinutes('2026-12-11T23:59:00+05:30', 1).toISOString()).toBe(
      '2026-12-11T18:30:00.000Z',
    );
    expect(minutesBetween('2026-12-11T14:00:00+05:30', '2026-12-11T15:30:00+05:30')).toBe(90);
    expect(minutesBetween('2026-12-11T15:30:00+05:30', '2026-12-11T14:00:00+05:30')).toBe(-90);
    // Rounds to the nearest whole minute.
    expect(minutesBetween('2026-12-11T14:00:00+05:30', '2026-12-11T14:00:31+05:30')).toBe(1);
  });
});

describe('addMonths (the API rule for verified_until, ADR-012)', () => {
  it('adds calendar months and clamps to the last day of a shorter month', () => {
    expect(addMonths('2026-12-11', 6)).toBe('2027-06-11');
    expect(addMonths('2026-08-31', 6)).toBe('2027-02-28');
    expect(addMonths('2027-08-31', 6)).toBe('2028-02-29');
    expect(addMonths('2028-02-29', 12)).toBe('2029-02-28');
    expect(addMonths('2028-02-29', 48)).toBe('2032-02-29');
    expect(addMonths('2026-10-31', 1)).toBe('2026-11-30');
  });

  it('crosses year ends both ways and handles 0, 1 and 60', () => {
    expect(addMonths('2026-12-31', 1)).toBe('2027-01-31');
    expect(addMonths('2026-07-31', 6)).toBe('2027-01-31');
    expect(addMonths('2027-01-31', -2)).toBe('2026-11-30');
    expect(addMonths('2026-12-11', 0)).toBe('2026-12-11');
    expect(addMonths('2026-12-11', 60)).toBe('2031-12-11');
  });
});

describe('hhmmToMinutes / minutesToHhmm', () => {
  it('round-trips wall-clock times', () => {
    expect(hhmmToMinutes('00:00')).toBe(0);
    expect(hhmmToMinutes('08:10')).toBe(490);
    expect(hhmmToMinutes('23:59')).toBe(1439);
    expect(minutesToHhmm(0)).toBe('00:00');
    expect(minutesToHhmm(490)).toBe('08:10');
    expect(minutesToHhmm(1439)).toBe('23:59');
    for (let m = 0; m < 1440; m += 7) expect(hhmmToMinutes(minutesToHhmm(m))).toBe(m);
  });

  it('treats a missing minute part as zero', () => {
    expect(hhmmToMinutes('9')).toBe(540);
    expect(hhmmToMinutes('')).toBe(0);
  });
});

describe('formatters (always IST, never the device zone)', () => {
  afterEach(() => vi.useRealTimers());

  it('formats times in 12-hour IST', () => {
    expect(formatTime('2026-12-11T14:00:00+05:30')).toBe('2:00 PM');
    expect(formatTime('2026-12-11T18:30:00Z')).toBe('12:00 AM');
    expect(formatTime('2026-12-11T06:30:00Z')).toBe('12:00 PM');
    expect(formatTimeShort('2026-12-11T14:00:00+05:30')).toBe('2 PM');
    expect(formatTimeShort('2026-12-11T14:30:00+05:30')).toBe('2:30 PM');
    expect(formatTimeRange('2026-12-11T19:10:00+05:30', '2026-12-11T20:00:00+05:30')).toBe(
      '7:10 PM – 8:00 PM',
    );
  });

  it('formats dates from either a timestamp or a YYYY-MM-DD date', () => {
    expect(formatDate('2026-12-11')).toBe('Fri 11 Dec');
    expect(formatDate('2026-12-11T23:59:00+05:30')).toBe('Fri 11 Dec');
    expect(formatDate('2026-12-11T18:30:00Z')).toBe('Sat 12 Dec');
    expect(formatLongDate('2026-12-11')).toBe('11 December 2026');
    expect(formatDayHeading('2026-12-11')).toBe('Friday 11 December');
    expect(formatShortDate('2027-06-30')).toBe('30 Jun 2027');
    expect(formatShortDate('2027-06-30T00:10:00+05:30')).toBe('30 Jun 2027');
  });
});
