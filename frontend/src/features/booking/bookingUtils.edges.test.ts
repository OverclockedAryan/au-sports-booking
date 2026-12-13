import { describe, expect, it } from 'vitest';
import { ApiError } from '@/lib/api/client';
import type { Booking, CourtSlots, Quota, Slot, SlotGrid } from '@/lib/api/types';
import { makeMe } from '@/test/utils';
import {
  bookingErrorNotice,
  cancelInfo,
  capacityHint,
  closedText,
  confirmLines,
  dailyLimitRule,
  dayLabel,
  findSlot,
  formatSlotRange,
  formatWhen,
  fullnessText,
  linkNotice,
  parseDeepLink,
  parseSportParam,
  quotaFor,
  quotaLine,
  remainingFor,
  spotsLeftOf,
  undoWindowMs,
  whenPhrase,
} from './bookingUtils';

const SETTINGS = makeMe().settings;
const iso = (hhmm: string, date = '2026-12-11') => `${date}T${hhmm}:00+05:30`;
const at = (hhmm: string, date?: string) => Date.parse(iso(hhmm, date));

const slot = (over: Partial<Slot> = {}): Slot => ({
  start: iso('16:00'),
  end: iso('17:00'),
  capacity: 4,
  booked_count: 1,
  spots_left: 3,
  state: 'open',
  is_mine: false,
  my_booking_id: null,
  block_reason: null,
  ...over,
});

const court = (over: Partial<CourtSlots> = {}): CourtSlots => ({
  venue_id: 1,
  name: 'Court 1',
  capacity: 4,
  slots: [slot()],
  ...over,
});

const booking = (over: Partial<Booking> = {}): Booking => ({
  id: 'b-1',
  user_id: 'u-1',
  venue_id: 1,
  sport_id: 1,
  booking_date: '2026-12-11',
  start_time: iso('16:00'),
  end_time: iso('17:00'),
  status: 'CONFIRMED',
  spot_no: 1,
  cancellation_reason: null,
  no_show_at: null,
  created_at: iso('09:00'),
  booked_count: 1,
  capacity: 4,
  venue_name: 'Court 1',
  sport_name: 'Badminton',
  cancel_until: null,
  undo_until: null,
  ...over,
});

describe('cancelInfo boundaries (Rule 6, mirrors the server)', () => {
  it('allows cancelling exactly at start − cutoff, not a millisecond later', () => {
    expect(cancelInfo(booking(), SETTINGS, at('15:30')).canCancel).toBe(true);
    expect(cancelInfo(booking(), SETTINGS, at('15:30') + 1).canCancel).toBe(false);
  });

  it('with a cutoff of 0 allows strictly before the start only', () => {
    const s = { ...SETTINGS, self_cancel_cutoff_mins: 0 };
    expect(cancelInfo(booking(), s, at('16:00') - 1)).toMatchObject({
      canCancel: true,
      untilStart: true,
    });
    expect(cancelInfo(booking(), s, at('16:00')).canCancel).toBe(false);
  });

  it('keeps the grace window up to exactly created_at + 3 min, but never after the end', () => {
    const fresh = booking({ created_at: iso('15:50') });
    expect(cancelInfo(fresh, SETTINGS, at('15:53'))).toMatchObject({
      canCancel: true,
      graceOnly: true,
    });
    expect(cancelInfo(fresh, SETTINGS, at('15:53') + 1).canCancel).toBe(false);
    // Booked 1 minute before the end of the last slot: the undo stops at end_time.
    const lastMinute = booking({
      start_time: iso('19:10'),
      end_time: iso('20:00'),
      created_at: iso('19:59'),
    });
    expect(cancelInfo(lastMinute, SETTINGS, at('20:00')).canCancel).toBe(false);
    expect(undoWindowMs(lastMinute)).toBe(60_000);
  });

  it('never offers cancelling a booking that is no longer CONFIRMED', () => {
    for (const status of ['NO_SHOW', 'CANCELLED_BY_USER', 'CANCELLED_BY_ADMIN'] as const) {
      expect(
        cancelInfo(booking({ status, created_at: iso('14:19') }), SETTINGS, at('14:20')).canCancel,
      ).toBe(false);
    }
  });

  it('caps the undo window by the server-sent undo_until and never goes negative', () => {
    expect(
      undoWindowMs(booking({ created_at: iso('14:00'), undo_until: '2026-12-11T14:01:30+05:30' })),
    ).toBe(90_000);
    expect(undoWindowMs(booking({ created_at: iso('17:30') }))).toBe(0);
  });
});

describe('confirmLines at the edges', () => {
  it('uses "Tapped by mistake?" right after the cutoff, and "any time before" for cutoff 0', () => {
    const lines = confirmLines({
      slot: slot(),
      settings: SETTINGS,
      serverNow: at('15:31'),
      quota: null,
      when: 'today',
    });
    expect(lines.cancel).toBe('Tapped by mistake? You can undo it within 3 minutes.');
    expect(lines.quota).toBeNull();
    const zero = confirmLines({
      slot: slot(),
      settings: { ...SETTINGS, self_cancel_cutoff_mins: 0 },
      serverNow: at('15:59'),
      quota: { limit: 3, remaining: 2, scope: 'per_court', usedUp: false },
      when: 'on Sat 12 Dec',
    });
    expect(zero.cancel).toBe('Changed your mind? Cancel free any time before 4:00 PM.');
    expect(zero.quota).toBe('This uses 1 of your 3 bookings on this court on Sat 12 Dec.');
  });

  it('never promises the last spot on a whole court', () => {
    const whole = slot({ capacity: 1, spots_left: 1, booked_count: 0, state: 'last' });
    expect(
      confirmLines({
        slot: whole,
        settings: SETTINGS,
        serverNow: at('14:00'),
        quota: null,
        when: 'today',
      }).lastSpot,
    ).toBe(false);
  });
});

describe('IST day words', () => {
  it('say Today / Tomorrow / Yesterday around midnight', () => {
    expect(dayLabel('2026-12-12', '2026-12-11')).toBe('Tomorrow');
    expect(dayLabel('2026-12-10', '2026-12-11')).toBe('Yesterday');
    expect(dayLabel('2026-12-31', undefined)).toBe('Thu 31 Dec');
    expect(dayLabel('2027-01-01', '2026-12-31')).toBe('Tomorrow');
    expect(whenPhrase('2026-12-12', '2026-12-11')).toBe('on Sat 12 Dec');
    expect(whenPhrase(undefined, '2026-12-11')).toBe('today');
    // A slot starting at 00:00 IST belongs to the new day even though UTC is still the old one.
    expect(formatWhen('2026-12-11T18:30:00Z', '2026-12-11T19:30:00Z', '2026-12-11')).toBe(
      'Tomorrow, 12:00 – 1:00 AM',
    );
  });

  it('writes the shorter final slot and AM/PM crossings correctly', () => {
    expect(formatSlotRange(iso('19:10'), iso('20:00'))).toBe('7:10 – 8:00 PM');
    expect(formatSlotRange(iso('23:30'), iso('00:00', '2026-12-12'))).toBe('11:30 PM – 12:00 AM');
  });
});

describe('quota', () => {
  const quota: Quota = {
    date: '2026-12-11',
    quota_scope: 'per_court',
    sports: [{ sport_id: 1, sport_name: 'Badminton', used: 1, limit: 2, remaining: 1 }],
    venues: [
      { venue_id: 1, name: 'Court 1', used: 2, limit: 2, remaining: 0 },
      { venue_id: 2, name: 'Court 2', used: 0, limit: 2, remaining: 2 },
      { venue_id: 9, name: 'Table 1', used: 0, limit: 5, remaining: 5 },
    ],
    max_courts_per_day: null,
    courts_used: 1,
  };

  it('per court: takes the best court of this sport only, ignoring other sports', () => {
    expect(quotaFor(quota, 1, [1, 2])).toEqual({
      limit: 2,
      remaining: 2,
      scope: 'per_court',
      usedUp: false,
    });
    expect(quotaFor(quota, 1, [1])).toMatchObject({ remaining: 0, usedUp: true });
    expect(quotaFor(quota, 1, [])).toMatchObject({ remaining: 2 });
    expect(quotaFor(quota, 7, [1])).toBeNull();
    expect(quotaFor(undefined, 1)).toBeNull();
    const usedUp = quotaFor(quota, 1, [1])!;
    expect(quotaLine(usedUp, 'today')).toBe("You've used your bookings on every court today");
    expect(quotaLine({ ...usedUp, usedUp: false }, 'today')).toBe(
      'You can book 2 spots per court today',
    );
    expect(dailyLimitRule(usedUp)).toBe('Up to 2 bookings per court a day');
  });

  it('only counts quota for the same day as the booking', () => {
    expect(remainingFor(quota, booking({ venue_id: 2 }))).toEqual({ remaining: 2, limit: 2 });
    expect(remainingFor(quota, booking({ booking_date: '2026-12-12' }))).toBeNull();
    expect(remainingFor({ ...quota, quota_scope: 'per_sport' }, booking())).toEqual({
      remaining: 1,
      limit: 2,
    });
  });
});

describe('Invite friends deep link (hostile input)', () => {
  const parse = (qs: string) => parseDeepLink(new URLSearchParams(qs));

  it.each([
    'sport=0&venue=1&start=2026-12-11T16:00:00%2B05:30',
    'sport=-1&venue=1&start=2026-12-11T16:00:00%2B05:30',
    'sport=1.5&venue=1&start=2026-12-11T16:00:00%2B05:30',
    'sport=abc&venue=1&start=2026-12-11T16:00:00%2B05:30',
    'sport=1&venue=0&start=2026-12-11T16:00:00%2B05:30',
    'sport=1&venue=Infinity&start=2026-12-11T16:00:00%2B05:30',
    'sport=1&venue=1e400&start=2026-12-11T16:00:00%2B05:30',
    'sport=1&venue=1&start=not-a-date',
    'sport=1&venue=1&start=',
    'sport=1&venue=1&start=%3Cscript%3E',
  ])('rejects %s', (qs) => {
    expect(parse(qs)).toBeNull();
  });

  it('keeps the first value of a repeated parameter and ignores extra ones', () => {
    const link = parse('sport=1&sport=2&venue=4&venue=5&start=2026-12-11T17:00:00%2B05:30&evil=1');
    expect(link).toMatchObject({ sportId: 1, venueId: 4 });
  });

  it('reads the IST date of a UTC start (23:59 vs 00:00 IST)', () => {
    expect(parse('sport=1&venue=1&start=2026-12-11T18:29:00Z')?.date).toBe('2026-12-11');
    expect(parse('sport=1&venue=1&start=2026-12-11T18:30:00Z')?.date).toBe('2026-12-12');
  });

  it('parses only positive integer sports', () => {
    expect(parseSportParam(new URLSearchParams('sport=3'))).toBe(3);
    expect(parseSportParam(new URLSearchParams('sport=03'))).toBe(3);
    expect(parseSportParam(new URLSearchParams('sport='))).toBeUndefined();
    expect(parseSportParam(new URLSearchParams(''))).toBeUndefined();
  });
});

describe('slot lookups and wording', () => {
  const grid: SlotGrid = {
    date: '2026-12-11',
    server_time: iso('14:20'),
    sport_id: 1,
    venues: [court({ slots: [slot({ state: 'blocked', block_reason: 'Practice' })] })],
  };

  it('finds a slot by instant, whatever offset the link used', () => {
    expect(findSlot(grid, 1, '2026-12-11T10:30:00Z')).not.toBeNull();
    expect(findSlot(grid, 2, iso('16:00'))).toBeNull();
    expect(findSlot(undefined, 1, iso('16:00'))).toBeNull();
  });

  it('never shows negative spots or a fake count for whole courts', () => {
    expect(spotsLeftOf({ booked_count: 5, capacity: 4 })).toBe(0);
    expect(fullnessText(1, 1)).toBe('Whole court');
    expect(fullnessText(3, 4)).toBe('3 of 4 booked');
    expect(capacityHint([], false)).toBe('');
    expect(capacityHint([court({ capacity: 1 })], false)).toBe(
      'Each court is booked as a whole — one booking takes the court. Tap a time to book it.',
    );
    expect(capacityHint([court(), court({ capacity: 2 })], true)).toBe(
      'Courts fit different numbers of players. Click a time to book 1 spot.',
    );
  });

  it('explains every non-bookable link state in words', () => {
    const c = court();
    expect(linkNotice(c, slot({ state: 'open' }), null)).toBeNull();
    expect(linkNotice(c, slot({ state: 'full' }), null)?.text).toBe(
      'All 4 spots on Court 1 at 4:00 PM are booked. Pick another time below.',
    );
    expect(linkNotice(court({ capacity: 1 }), slot({ state: 'full' }), null)?.text).toBe(
      'Court 1 at 4:00 PM is already booked. Pick another time below.',
    );
    expect(linkNotice(c, slot({ state: 'blocked', block_reason: null }), null)?.text).toBe(
      'The sports office closed Court 1 at 4:00 PM. Pick another time below.',
    );
    expect(
      linkNotice(c, slot({ state: 'limit' }), {
        limit: 1,
        remaining: 0,
        scope: 'per_court',
        usedUp: true,
      })?.text,
    ).toBe("So you can't book Court 1 at 4:00 PM. Try another court, or book again tomorrow.");
    expect(linkNotice(c, slot({ state: 'past' }), null)?.title).toBe(
      "That time isn't available any more — here are today's times.",
    );
  });

  it('turns booking errors into banners, and leaves network/server errors to the sheet', () => {
    const c = court();
    const s = slot();
    const notice = (code: string) => bookingErrorNotice(new ApiError(409, code, 'x'), c, s);
    expect(notice('SLOT_FULL')?.title).toBe('Sorry, that spot just went.');
    expect(
      bookingErrorNotice(new ApiError(409, 'SLOT_FULL', 'x'), court({ capacity: 1 }), s)?.text,
    ).toBe(
      'Someone booked Court 1 at 4:00 PM a moment ago. The times below are up to date — pick another one.',
    );
    expect(notice('ALREADY_BOOKED_THIS_SLOT')).toMatchObject({
      title: 'You already have a spot at this time.',
      myBookingsLink: true,
    });
    expect(notice('QUOTA_EXCEEDED')?.title).toBe("You've used all your bookings for today.");
    expect(notice('INVALID_WINDOW')?.title).toBe('That time can no longer be booked.');
    expect(notice('ACCOUNT_UNVERIFIED')?.title).toBe(
      'Your ID needs to be approved before you can book.',
    );
    const closed = notice('SLOT_UNAVAILABLE')!;
    expect(closed.title).toBe('This time is closed now.');
    expect(closedText(closed, grid)).toBe(
      'The sports office closed Court 1 at 4:00 PM for “Practice”. Pick another time below.',
    );
    expect(closedText(closed, undefined)).toBe(closed.text);
    expect(notice('SLOT_FULL')!.id).not.toBe(notice('SLOT_FULL')!.id);
    expect(bookingErrorNotice(new ApiError(0, 'NETWORK_ERROR', ''), c, s)).toBeNull();
    expect(bookingErrorNotice(new ApiError(500, 'SERVER_ERROR', ''), c, s)).toBeNull();
    expect(bookingErrorNotice(new Error('boom'), c, s)).toBeNull();
  });
});
