import { describe, expect, it } from 'vitest';
import { initialsOf } from './initials';

const isWellFormed = (s: string) =>
  !/[\uD800-\uDBFF](?![\uDC00-\uDFFF])|(?<![\uD800-\uDBFF])[\uDC00-\uDFFF]/.test(s);

describe('initialsOf', () => {
  it('takes the first and last initials, upper-cased', () => {
    expect(initialsOf('Aarav Patel')).toBe('AP');
    expect(initialsOf('ananya r iyer')).toBe('AI');
    expect(initialsOf('Sonia')).toBe('S');
  });

  it('ignores extra whitespace (tabs, newlines, double spaces)', () => {
    expect(initialsOf('  Ravi \t\n  Kumar  ')).toBe('RK');
  });

  it('shows "?" for an empty or blank name', () => {
    expect(initialsOf('')).toBe('?');
    expect(initialsOf('   ')).toBe('?');
  });

  it('keeps non-Latin scripts (Devanagari, Gujarati, Arabic)', () => {
    expect(initialsOf('आरव पटेल')).toBe('आप');
    expect(initialsOf('મીરા વોરા')).toBe('મવ');
    expect(initialsOf('زينب خان')).toBe('زخ');
  });

  it('never splits an emoji or other astral character in half', () => {
    const initials = initialsOf('😀 Smile');
    expect(isWellFormed(initials)).toBe(true);
    expect(initials).toBe('😀S');
    expect(initialsOf('𝒜lpha 𝒵eta')).toBe('𝒜𝒵');
  });

  it('stays short for a very long name', () => {
    expect(initialsOf(`${'Long '.repeat(200)}Name`)).toBe('LN');
  });
});
