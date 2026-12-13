import { describe, expect, it } from 'vitest';
import { ApiError } from '@/lib/api/client';
import type { Block } from '@/lib/api/types';
import {
  blockErrorText,
  canPreview,
  compactHhmmRange,
  compactRange,
  courtsLabel,
  groupBlocks,
  initialDraft,
  lastAllowedDay,
  listShortDates,
  longShortDate,
  namesPhrase,
  seriesLimitLabel,
  shortName,
  targetsFor,
  toBlockInput,
  validateDraft,
  weekdayOf,
  weekdaysPhrase,
  type BlockDraft,
  type BlockRules,
} from './blockModel';

const RULES: BlockRules = {
  today: '2026-12-11',
  maxSeriesDays: 183,
  granularity: 15,
  opening: '08:00',
  closing: '20:00',
};

const draft = (over: Partial<BlockDraft> = {}): BlockDraft => ({
  ...initialDraft(RULES),
  venueIds: [2, 1],
  reason: ' Practice ',
  ...over,
});

describe('weekdays and dates', () => {
  it('reads weekdays in IST (0 = Monday)', () => {
    expect(weekdayOf('2026-12-11')).toBe(4);
    expect(weekdayOf('2026-12-14')).toBe(0);
    expect(weekdayOf('2026-12-13')).toBe(6);
  });

  it('phrases weekday sets plainly', () => {
    expect(weekdaysPhrase([0, 1, 2, 3, 4, 5, 6])).toBe('every day');
    expect(weekdaysPhrase([4, 3, 2, 1, 0])).toBe('weekdays');
    expect(weekdaysPhrase([4, 0, 2, 0])).toBe('Mon, Wed and Fri');
    expect(weekdaysPhrase([5])).toBe('Sat');
    expect(weekdaysPhrase([])).toBe('');
  });

  it('lists dates compactly, grouping by month and summarising long lists', () => {
    expect(longShortDate('2027-04-30')).toBe('30 Apr 2027');
    expect(listShortDates(['2026-12-19', '2026-12-15', '2026-12-17'])).toBe('15, 17 and 19 Dec');
    expect(listShortDates(['2027-01-02', '2026-12-30'])).toBe('30 Dec and 2 Jan');
    expect(listShortDates(['2026-12-15'])).toBe('15 Dec');
    expect(listShortDates([])).toBe('');
    const many = Array.from(
      { length: 8 },
      (_, i) => `2026-12-${String(15 + i * 2).padStart(2, '0')}`,
    );
    expect(listShortDates(many)).toBe('8 days between 15 Dec and 29 Dec');
  });

  it('writes series limits in months, weeks or days', () => {
    expect(seriesLimitLabel(183)).toBe('6 months');
    expect(seriesLimitLabel(28)).toBe('4 weeks');
    expect(seriesLimitLabel(10)).toBe('10 days');
  });
});

describe('names and ranges', () => {
  it('shortens names to "First L." and joins them', () => {
    expect(shortName('Aarav Patel')).toBe('Aarav P.');
    expect(shortName('  Neha  Sharma ')).toBe('Neha S.');
    expect(shortName('Sonia')).toBe('Sonia');
    expect(namesPhrase(['Aarav Patel'])).toBe('Aarav P.');
    expect(namesPhrase(['Aarav Patel', 'Neha Sharma'])).toBe('Aarav P. and Neha S.');
    expect(namesPhrase(['A B', 'C D', 'E F', 'G H', 'I J'])).toBe('A B., C D., E F. and 2 more');
    expect(namesPhrase([])).toBe('');
  });

  it('never cuts an emoji or astral letter in half in a short name', () => {
    expect(shortName('Riya 😀Shah')).toBe('Riya 😀.');
    expect(shortName('Kabir 𝒵eta')).toBe('Kabir 𝒵.');
  });

  it('writes one AM/PM when both ends share it', () => {
    expect(compactRange('2026-12-11T16:00:00+05:30', '2026-12-11T18:00:00+05:30')).toBe(
      '4:00 – 6:00 PM',
    );
    expect(compactHhmmRange('11:00', '13:00')).toBe('11:00 AM – 1:00 PM');
  });
});

describe('the block draft', () => {
  it('starts at 4 PM for an hour, clamped to opening hours', () => {
    expect(initialDraft(RULES)).toMatchObject({
      firstDay: '2026-12-11',
      start: '16:00',
      end: '17:00',
      repeat: false,
      weekdays: [4],
      until: '2027-01-07',
    });
    const short = initialDraft({ ...RULES, opening: '06:00', closing: '10:30' });
    expect([short.start, short.end]).toEqual(['09:30', '10:30']);
    const late = initialDraft({ ...RULES, opening: '17:00', closing: '22:00' });
    expect([late.start, late.end]).toEqual(['17:00', '18:00']);
  });

  it('validates every field with a plain sentence', () => {
    expect(validateDraft(draft(), RULES)).toEqual({});
    const errors = validateDraft(
      draft({ venueIds: [], firstDay: '2026-12-10', start: '17:00', end: '16:00', reason: '  ' }),
      RULES,
    );
    expect(errors).toEqual({
      courts: 'Pick at least one court.',
      firstDay: "The first day can't be in the past.",
      times: 'The end time must be after the start time.',
      reason: 'Write the reason students will see.',
    });
    expect(validateDraft(draft({ start: '16:00', end: '16:00' }), RULES).times).toBe(
      'The end time must be after the start time.',
    );
    expect(validateDraft(draft({ start: '16:05', end: '17:00' }), RULES).times).toBe(
      'Use 15-minute steps (for example 4:00 or 4:15).',
    );
    expect(validateDraft(draft({ start: '', end: '17:00' }), RULES).times).toBe(
      'Pick a start and an end time.',
    );
    expect(validateDraft(draft({ firstDay: '' }), RULES).firstDay).toBe('Pick the first day.');
  });

  it('checks repeats: weekdays, last day order and the series limit (inclusive)', () => {
    const repeat = (over: Partial<BlockDraft>) =>
      validateDraft(draft({ repeat: true, ...over }), RULES);
    expect(repeat({ weekdays: [] }).weekdays).toBe('Pick at least one day of the week.');
    expect(repeat({ until: '' }).until).toBe('Pick the last day.');
    expect(repeat({ until: '2026-12-10' }).until).toBe('The last day must be after the first day.');
    expect(lastAllowedDay({ firstDay: '2026-12-11' }, RULES)).toBe('2027-06-11');
    expect(repeat({ until: '2027-06-11' }).until).toBeUndefined();
    expect(repeat({ until: '2027-06-12' }).until).toBe(
      'Up to 6 months ahead. Pick an earlier day.',
    );
  });

  it('can preview without a reason but not without courts or times', () => {
    expect(canPreview(validateDraft(draft({ reason: '' }), RULES))).toBe(true);
    expect(canPreview(validateDraft(draft({ venueIds: [] }), RULES))).toBe(false);
  });

  it('builds the API body: sorted courts, trimmed reason, dates or a recurrence', () => {
    expect(toBlockInput(draft())).toEqual({
      venue_ids: [1, 2],
      start_time: '16:00',
      end_time: '17:00',
      reason: 'Practice',
      dates: ['2026-12-11'],
    });
    expect(toBlockInput(draft({ repeat: true, weekdays: [4, 0], until: '2027-01-07' }))).toEqual({
      venue_ids: [1, 2],
      start_time: '16:00',
      end_time: '17:00',
      reason: 'Practice',
      recurrence: { weekdays: [0, 4], from_date: '2026-12-11', to_date: '2027-01-07' },
    });
  });
});

const row = (over: Partial<Block>): Block => ({
  id: 'b1',
  venue_id: 1,
  recurrence_group_id: null,
  block_date: '2026-12-11',
  start_time: '2026-12-11T18:00:00+05:30',
  end_time: '2026-12-11T19:00:00+05:30',
  reason: 'Practice',
  created_at: '2026-12-01T10:00:00+05:30',
  venue_name: 'Court 1',
  sport_name: 'Badminton',
  created_by_name: 'Sonia Mehta',
  ...over,
});

describe('grouping blocks into cards', () => {
  const series = [
    row({
      id: 's1',
      recurrence_group_id: 'g',
      block_date: '2026-12-14',
      start_time: '2026-12-14T18:00:00+05:30',
      end_time: '2026-12-14T19:00:00+05:30',
      cancelled_students_count: 2,
    }),
    row({ id: 's2', recurrence_group_id: 'g', venue_id: 2, venue_name: 'Court 2' }),
    row({ id: 's3', recurrence_group_id: 'g', cancelled_students_count: 1 }),
    // One day of the series moved to another time: its own card.
    row({
      id: 's4',
      recurrence_group_id: 'g',
      block_date: '2026-12-16',
      start_time: '2026-12-16T17:00:00+05:30',
      end_time: '2026-12-16T18:00:00+05:30',
    }),
    row({
      id: 'one',
      venue_id: 7,
      venue_name: 'Table 1',
      sport_name: 'Table tennis',
      block_date: '2026-12-12',
      start_time: '2026-12-12T09:00:00+05:30',
      end_time: '2026-12-12T10:00:00+05:30',
      reason: 'Repair',
    }),
  ];

  it('groups by series + time + reason and sorts cards by their first row', () => {
    const groups = groupBlocks(series);
    expect(groups.map((g) => g.rows.map((r) => r.id))).toEqual([
      ['s3', 's2', 's1'],
      ['one'],
      ['s4'],
    ]);
    const [main, single] = groups;
    expect(main).toMatchObject({
      dates: ['2026-12-11', '2026-12-14'],
      start: '18:00',
      end: '19:00',
      isSeries: true,
      weekdays: [0, 4],
      until: '2026-12-14',
      cancelledStudents: 3,
    });
    expect(main.nextRows.map((r) => r.id)).toEqual(['s3', 's2']);
    expect(courtsLabel(main.courts)).toBe('Badminton · Court 1, Court 2');
    expect(single).toMatchObject({ isSeries: false, cancelledStudents: undefined });
    expect(courtsLabel([...main.courts, ...single.courts])).toBe(
      'Badminton · Court 1, Court 2 · Table tennis · Table 1',
    );
    expect(groupBlocks([])).toEqual([]);
  });

  it('targets the right rows for "this day" vs "the whole series"', () => {
    const [main, single] = groupBlocks(series);
    expect(targetsFor(main, 'all')).toEqual({ ids: ['s3'], scope: 'series' });
    expect(targetsFor(main, 'day')).toEqual({ ids: ['s3', 's2'], scope: 'single' });
    expect(targetsFor(single, 'day')).toEqual({ ids: ['one'], scope: 'single' });
  });
});

describe('blockErrorText', () => {
  it("keeps the server's plain detail for overlaps, ranges and validation", () => {
    const overlap = new ApiError(
      409,
      'SLOT_UNAVAILABLE',
      'This overlaps another block on the same court.',
    );
    expect(blockErrorText(overlap)).toBe('This overlaps another block on the same court.');
    expect(blockErrorText(new ApiError(400, 'INVALID_BLOCK_RANGE', 'Up to 183 days.'))).toBe(
      'Up to 183 days.',
    );
  });

  it('uses the standard copy for anything else', () => {
    expect(blockErrorText(new ApiError(403, 'FORBIDDEN_ROLE', 'nope'))).toBe(
      "You don't have access to this. Ask a Super admin if something needs fixing.",
    );
    expect(blockErrorText(new ApiError(0, 'NETWORK_ERROR', ''))).toBe(
      "We couldn't reach the server. Check your connection and try again.",
    );
  });
});
