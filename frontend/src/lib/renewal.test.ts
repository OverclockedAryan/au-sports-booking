import { describe, expect, it } from 'vitest';
import { DEFAULT_RENEWAL_MONTHS, renewalEvery, renewalMonths } from './renewal';

/* ADR-012: student copy reads `verification_validity_months` from GET /me settings. */
describe('renewalMonths', () => {
  it('uses the configured period when it is a whole number from 1 to 60', () => {
    expect(renewalMonths(6)).toBe(6);
    expect(renewalMonths(1)).toBe(1);
    expect(renewalMonths(12)).toBe(12);
    expect(renewalMonths(60)).toBe(60);
  });

  it.each([
    ['missing', undefined],
    ['null', null],
    ['zero', 0],
    ['negative', -6],
    ['61', 61],
    ['a float', 6.5],
    ['a numeric string', '12'],
    ['an empty string', ''],
    ['NaN', Number.NaN],
    ['Infinity', Number.POSITIVE_INFINITY],
    ['huge', 1e12],
    ['MAX_SAFE_INTEGER + 1', Number.MAX_SAFE_INTEGER + 1],
    ['a boolean', true],
    ['an array', [6]],
    ['an object', { months: 6 }],
  ])('falls back to 6 when the value is %s', (_label, value) => {
    expect(renewalMonths(value)).toBe(DEFAULT_RENEWAL_MONTHS);
    expect(DEFAULT_RENEWAL_MONTHS).toBe(6);
  });
});

describe('renewalEvery', () => {
  it('writes the period in words, singular for one month', () => {
    expect(renewalEvery(6)).toBe('every 6 months');
    expect(renewalEvery(1)).toBe('every 1 month');
    expect(renewalEvery(24)).toBe('every 24 months');
    expect(renewalEvery(null)).toBe('every 6 months');
    expect(renewalEvery('1')).toBe('every 6 months');
  });
});
