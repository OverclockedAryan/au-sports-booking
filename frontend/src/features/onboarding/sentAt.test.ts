import { describe, expect, it } from 'vitest';
import { formatSentAt } from './sentAt';

const NOW = Date.parse('2026-12-11T00:05:00+05:30');

describe('formatSentAt', () => {
  it('says Today / Yesterday with the IST time, else the date', () => {
    expect(formatSentAt('2026-12-11T00:01:00+05:30', NOW)).toBe('Today, 12:01 AM');
    expect(formatSentAt('2026-12-10T23:59:00+05:30', NOW)).toBe('Yesterday, 11:59 PM');
    expect(formatSentAt('2026-12-08T09:00:00+05:30', NOW)).toBe('Tue 8 Dec, 9:00 AM');
  });

  it('uses the IST day for a UTC timestamp (18:30 UTC is already the next IST day)', () => {
    expect(formatSentAt('2026-12-10T18:31:00Z', NOW)).toBe('Today, 12:01 AM');
    expect(formatSentAt('2026-12-10T18:29:00Z', new Date(NOW))).toBe('Yesterday, 11:59 PM');
  });
});
