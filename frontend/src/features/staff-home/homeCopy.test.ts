import { describe, expect, it } from 'vitest';
import {
  courtList,
  dayLabel,
  firstName,
  greetingFor,
  lowerFirst,
  startsIn,
  waitedLong,
} from './homeCopy';

describe('homeCopy', () => {
  it('greets by the server IST hour (not the device zone)', () => {
    expect(greetingFor('2026-12-11T00:00:00+05:30')).toBe('Good morning');
    expect(greetingFor('2026-12-11T11:59:00+05:30')).toBe('Good morning');
    expect(greetingFor('2026-12-11T12:00:00+05:30')).toBe('Good afternoon');
    expect(greetingFor('2026-12-11T16:59:00+05:30')).toBe('Good afternoon');
    expect(greetingFor('2026-12-11T17:00:00+05:30')).toBe('Good evening');
    // 06:00 UTC is 11:30 IST.
    expect(greetingFor('2026-12-11T06:00:00Z')).toBe('Good morning');
    expect(greetingFor('2026-12-11T18:29:00Z')).toBe('Good evening');
  });

  it('writes waits and start times plainly', () => {
    expect(waitedLong(-5)).toBe('0 minutes');
    expect(waitedLong(1)).toBe('1 minute');
    expect(waitedLong(59.6)).toBe('1 hour');
    expect(waitedLong(47 * 60)).toBe('47 hours');
    expect(waitedLong(48 * 60)).toBe('2 days');
    expect(startsIn(0)).toBe('now');
    expect(startsIn(-3)).toBe('now');
    expect(startsIn(10)).toBe('in 10 min');
    expect(startsIn(60)).toBe('in 1 h');
    expect(startsIn(80)).toBe('in 1 h 20 min');
  });

  it('labels days relative to the server date, across IST midnight', () => {
    const server = '2026-12-11T23:50:00+05:30';
    expect(dayLabel('2026-12-11T18:00:00+05:30', server)).toBe('Today');
    expect(dayLabel('2026-12-12T00:10:00+05:30', server)).toBe('Tomorrow');
    expect(dayLabel('2026-12-12T18:40:00Z', server)).toBe('Sunday');
  });

  it('lists courts and names compactly', () => {
    expect(courtList([])).toBe('Courts');
    expect(courtList(['Court 1'])).toBe('Court 1');
    expect(courtList(['Court 1', 'Court 2'])).toBe('Court 1 and Court 2');
    expect(courtList(['A', 'B', 'C', 'D'])).toBe('A + 3 more');
    expect(firstName('Ravi Kumar')).toBe('Ravi');
    expect(lowerFirst('Practice')).toBe('practice');
    expect(lowerFirst('')).toBe('');
  });
});
