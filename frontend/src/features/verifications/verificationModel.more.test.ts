import { describe, expect, it } from 'vitest';
import {
  admissionYears,
  FILTERS,
  firstName,
  paramsFor,
  programmeYear,
  sentLine,
  sourceLabel,
  waitedLong,
  waitedShort,
} from './verificationModel';

const NOW = Date.parse('2026-12-11T14:20:00+05:30');

describe('queue filters', () => {
  it('maps each filter to the API status and adds a trimmed search', () => {
    expect(FILTERS.map((f) => f.id)).toEqual([
      'waiting',
      'approved',
      'rejected',
      'expired',
      'expiring',
    ]);
    const firstPage = { page: 1, page_size: 25 };
    expect(paramsFor('waiting', '')).toEqual({ status: 'PENDING', ...firstPage });
    expect(paramsFor('rejected', '   ')).toEqual({ status: 'REVOKED', ...firstPage });
    expect(paramsFor('expiring', '  neha ', 3)).toEqual({
      status: 'APPROVED',
      expiring_within_days: 30,
      q: 'neha',
      page: 3,
      page_size: 25,
    });
    // Odd input is passed through as text (the API escapes LIKE wildcards).
    expect(paramsFor('approved', "%_' OR 1=1")).toEqual({
      status: 'APPROVED',
      q: "%_' OR 1=1",
      ...firstPage,
    });
  });
});

describe('waiting times', () => {
  it('writes short and long forms, never negative', () => {
    expect(waitedShort('2026-12-11T13:40:00+05:30', NOW)).toBe('40 min');
    expect(waitedShort('2026-12-11T09:20:00+05:30', NOW)).toBe('5 h');
    expect(waitedShort('2026-12-09T14:00:00+05:30', NOW)).toBe('2 d');
    expect(waitedShort('2026-12-11T15:00:00+05:30', NOW)).toBe('0 min');
    expect(waitedLong('2026-12-11T14:19:00+05:30', NOW)).toBe('1 minute');
    expect(waitedLong('2026-12-11T13:20:00+05:30', NOW)).toBe('1 hour');
    expect(waitedLong('2026-12-09T14:20:00+05:30', NOW)).toBe('2 days');
    expect(waitedLong('2026-12-10T14:21:00+05:30', NOW)).toBe('23 hours');
  });

  it('says when the photos were sent, by the IST day', () => {
    expect(sentLine(null, NOW)).toBe('photos not sent');
    expect(sentLine('2026-12-11T10:42:00+05:30', NOW)).toBe('sent today 10:42 AM');
    expect(sentLine('2026-12-10T18:31:00Z', NOW)).toBe('sent today 12:01 AM');
    expect(sentLine('2026-12-10T16:00:00+05:30', NOW)).toBe('sent Thu 10 Dec 4:00 PM');
    expect(sentLine('2026-12-11T10:42:00+05:30', null)).toBe('sent Fri 11 Dec 10:42 AM');
  });
});

describe('labels', () => {
  it('copes with missing details', () => {
    expect(
      programmeYear({ program: { id: 1, name: 'BTech', duration_years: 4 }, admission_year: 2024 }),
    ).toBe('BTech · 2024');
    expect(programmeYear({ program: null, admission_year: null })).toBe('No programme · no year');
    expect(firstName(' Neha Sharma')).toBe('Neha');
    expect(sourceLabel('validity_months')).toBe('from the re-check period');
    expect(sourceLabel('programme_end')).toBe('from programme length');
    expect(sourceLabel(null)).toBe('from the booking rules');
  });

  it('offers ten admission years from next year down', () => {
    const years = admissionYears(2026);
    expect(years[0]).toBe(2027);
    expect(years.at(-1)).toBe(2018);
    expect(years).toHaveLength(10);
  });
});
