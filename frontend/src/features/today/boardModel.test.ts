import { describe, expect, it } from 'vitest';
import type { RosterCourt, RosterPlayer, RosterSlot } from '@/lib/api/types';
import {
  boardColumns,
  capacityLabel,
  cellAccessibleName,
  cellKind,
  courtLabel,
  currentColumnIndex,
  firstName,
  firstOpenColumnIndex,
  isPast,
  isRunning,
  lowerFirstChar,
  noShowAllowed,
  noShowCount,
  playerMeta,
  playersLabel,
  sameSlot,
  slotTiming,
} from './boardModel';

const at = (hhmm: string) => `2026-12-11T${hhmm}:00+05:30`;
const ms = (hhmm: string) => Date.parse(at(hhmm));

function player(overrides: Partial<RosterPlayer> = {}): RosterPlayer {
  return {
    booking_id: 'b1',
    user_id: 'u1',
    full_name: 'Ananya Rao',
    email: 'ananya.rao@ahduni.edu.in',
    program: { id: 1, name: 'BTech', duration_years: 4 },
    admission_year: 2024,
    status: 'CONFIRMED',
    no_show_at: null,
    created_at: at('10:00'),
    ...overrides,
  };
}

function slot(start: string, end: string, overrides: Partial<RosterSlot> = {}): RosterSlot {
  return {
    start: at(start),
    end: at(end),
    capacity: 4,
    booked_count: 0,
    spots_left: 4,
    block_reason: null,
    no_show_allowed_from: at(start.replace(/:00$/, ':10')),
    players: [],
    ...overrides,
  };
}

const court = (slots: RosterSlot[], name = 'Court 1'): RosterCourt => ({
  venue_id: 1,
  name,
  sport_id: 1,
  sport_name: 'Badminton',
  capacity: 4,
  slots,
});

describe('board columns', () => {
  it('merges slot times across courts, earliest first, comparing instants not strings', () => {
    const columns = boardColumns([
      court([slot('15:00', '16:00'), slot('14:00', '15:00')]),
      // Same instant as 14:00 IST, written in UTC.
      court([{ ...slot('14:00', '15:00'), start: '2026-12-11T08:30:00Z' }, slot('19:10', '20:00')]),
    ]);
    expect(columns.map((c) => c.start)).toEqual([at('14:00'), at('15:00'), at('19:10')]);
    expect(boardColumns([])).toEqual([]);
  });

  it('finds the running column and the first that has not ended', () => {
    const columns = boardColumns([court([slot('08:00', '09:00'), slot('09:00', '10:00')])]);
    expect(currentColumnIndex(columns, ms('07:59'))).toBe(-1);
    expect(currentColumnIndex(columns, ms('08:00'))).toBe(0);
    expect(currentColumnIndex(columns, ms('09:00'))).toBe(1); // end is exclusive
    expect(currentColumnIndex(columns, ms('10:00'))).toBe(-1);
    expect(firstOpenColumnIndex(columns, ms('07:00'))).toBe(0);
    expect(firstOpenColumnIndex(columns, ms('09:59'))).toBe(1);
    expect(firstOpenColumnIndex(columns, ms('10:00'))).toBe(2); // day over
  });

  it('compares selections by instant', () => {
    expect(sameSlot({ venueId: 1, start: at('14:00') }, 1, '2026-12-11T08:30:00Z')).toBe(true);
    expect(sameSlot({ venueId: 2, start: at('14:00') }, 1, at('14:00'))).toBe(false);
    expect(sameSlot(null, 1, at('14:00'))).toBe(false);
  });
});

describe('cells', () => {
  it('classifies closed > full > empty > partial', () => {
    expect(cellKind(slot('14:00', '15:00', { block_reason: 'Practice', spots_left: 0 }))).toBe(
      'closed',
    );
    expect(cellKind(slot('14:00', '15:00', { spots_left: 0, players: [player()] }))).toBe('full');
    // Capacity lowered below the booked count: never negative, still full.
    expect(cellKind(slot('14:00', '15:00', { spots_left: 0, capacity: 1 }))).toBe('full');
    expect(cellKind(slot('14:00', '15:00'))).toBe('empty');
    expect(cellKind(slot('14:00', '15:00', { spots_left: 3, players: [player()] }))).toBe(
      'partial',
    );
  });

  it('names each cell in words for screen readers', () => {
    const c = court([]);
    expect(cellAccessibleName(c, slot('14:00', '15:00'), true)).toBe(
      'Badminton Court 1, 2 PM (now): no players booked',
    );
    const busy = slot('14:00', '15:00', {
      booked_count: 3,
      spots_left: 1,
      players: [player(), player({ status: 'NO_SHOW' }), player()],
    });
    expect(cellAccessibleName(c, busy, false)).toBe(
      'Badminton Court 1, 2 PM: 3 of 4 players booked, 1 no-show',
    );
    expect(noShowCount(busy)).toBe(1);
    expect(cellAccessibleName(c, slot('18:00', '19:00', { block_reason: 'Practice' }), false)).toBe(
      'Badminton Court 1, 6 PM: closed, Practice',
    );
    const whole = slot('14:30', '15:30', { capacity: 1, booked_count: 1, players: [player()] });
    expect(cellAccessibleName(c, whole, false)).toBe(
      'Badminton Court 1, 2:30 PM: 1 of 1 player booked',
    );
  });
});

describe('timing (server clock)', () => {
  const s = slot('14:00', '15:00');

  it('says when the slot starts, runs or ended', () => {
    expect(slotTiming(s, ms('12:00'))).toBe('starts at 2:00 PM');
    expect(slotTiming(s, ms('13:20'))).toBe('starts in 40 min');
    expect(slotTiming(s, Date.parse('2026-12-11T13:59:50+05:30'))).toBe('starts in 1 min');
    expect(slotTiming(s, ms('14:00'))).toBe('started just now');
    expect(slotTiming(s, ms('14:20'))).toBe('started 20 min ago');
    expect(slotTiming(s, ms('15:00'))).toBe('ended at 3:00 PM');
    expect(isRunning(s, ms('14:59'))).toBe(true);
    expect(isRunning(s, ms('15:00'))).toBe(false);
    expect(isPast(s, ms('15:00'))).toBe(true);
    expect(isPast(s, ms('14:59'))).toBe(false);
  });

  it('allows a no-show from no_show_allowed_from exactly, not a second before', () => {
    expect(noShowAllowed(s, ms('14:10') - 1)).toBe(false);
    expect(noShowAllowed(s, ms('14:10'))).toBe(true);
  });
});

describe('labels', () => {
  it('writes courts, capacities and players plainly', () => {
    expect(courtLabel({ sport_name: 'Table tennis', name: 'Table 2' })).toBe(
      'Table tennis · Table 2',
    );
    expect(capacityLabel(1)).toBe('Whole court');
    expect(capacityLabel(4)).toBe('4 players');
    expect(playersLabel(1, 1)).toBe('1 of 1 player');
    expect(playersLabel(2, 4)).toBe('2 of 4 players');
  });

  it('copes with missing programme/year and unusual names', () => {
    expect(playerMeta({ program: null, admission_year: null })).toBe(
      'Programme not given · year not given',
    );
    expect(firstName('  Zainab   Khan ')).toBe('Zainab');
    expect(firstName('   ')).toBe('   ');
    expect(firstName('आरव पटेल')).toBe('आरव');
    expect(lowerFirstChar('Practice')).toBe('practice');
    expect(lowerFirstChar('')).toBe('');
    expect(lowerFirstChar('🏸 Match')).toBe('🏸 Match');
  });
});
