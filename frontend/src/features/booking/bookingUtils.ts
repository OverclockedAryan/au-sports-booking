/**
 * Pure helpers for the student booking screens (S05–S10, SD01–SD02): wording, pre-computed
 * times, quota lines, the Invite friends deep link and self-cancel rules. No React in here.
 * "Now" always comes from the server (`server_time` + elapsed), never the device clock alone.
 */
import { isApiError, type ApiError } from '@/lib/api/client';
import { getErrorMessage, messageForCode } from '@/lib/api/errors';
import { SELF_CANCEL_GRACE_MINS } from '@/lib/constants';
import type {
  Booking,
  CourtSlots,
  IsoDate,
  PublicSettings,
  Quota,
  Slot,
  SlotGrid,
  SlotState,
} from '@/lib/api/types';
import { addDays, formatDate, formatTime, IST_TIME_ZONE, toIstDateString } from '@/lib/time';

const MINUTE_MS = 60_000;
const ts = (iso: string) => Date.parse(iso);
const plural = (n: number, word: string) => `${n} ${word}${n === 1 ? '' : 's'}`;

/* ───────────────────────────── Dates & times ───────────────────────────── */

const longDayFormatter = new Intl.DateTimeFormat('en-GB', {
  timeZone: IST_TIME_ZONE,
  weekday: 'long',
  day: 'numeric',
  month: 'long',
});

/** "Friday 11 December" for a `YYYY-MM-DD` date (IST). */
export function formatLongDay(date: IsoDate): string {
  return longDayFormatter.format(new Date(`${date}T12:00:00+05:30`));
}

/** "Today" / "Tomorrow" / "Yesterday" / "Fri, 11 Dec". */
export function dayLabel(date: IsoDate, today: IsoDate | undefined): string {
  if (today) {
    if (date === today) return 'Today';
    if (date === addDays(today, 1)) return 'Tomorrow';
    if (date === addDays(today, -1)) return 'Yesterday';
  }
  return formatDate(date);
}

/** "today" or "on Sat, 12 Dec" — used inside sentences. */
export function whenPhrase(date: IsoDate | undefined, today: IsoDate | undefined): string {
  return !date || !today || date === today ? 'today' : `on ${formatDate(date)}`;
}

/** "2:00 – 3:00 PM", or "11:00 AM – 12:00 PM" when the halves of the day differ. */
export function formatSlotRange(start: string, end: string): string {
  const from = formatTime(start);
  const to = formatTime(end);
  return from.slice(-2) === to.slice(-2) ? `${from.slice(0, -3)} – ${to}` : `${from} – ${to}`;
}

/** "Today, 2:00 – 3:00 PM" */
export function formatWhen(start: string, end: string, today: IsoDate | undefined): string {
  return `${dayLabel(toIstDateString(start), today)}, ${formatSlotRange(start, end)}`;
}

/* ───────────────────────────── Slots & courts ───────────────────────────── */

export const isBookable = (state: SlotState) => state === 'open' || state === 'last';

/** Stable key for a court + slot start (the start is compared as an instant, not a string). */
export function slotKey(venueId: number, start: string): string {
  return `${venueId}|${ts(start)}`;
}

export function findSlot(
  grid: SlotGrid | undefined,
  venueId: number,
  start: string,
): { court: CourtSlots; slot: Slot } | null {
  const court = grid?.venues.find((c) => c.venue_id === venueId);
  const slot = court?.slots.find((s) => ts(s.start) === ts(start));
  return court && slot ? { court, slot } : null;
}

/** Helper line under the sport chips ("Each court fits 4 players. Tap a time to book 1 spot."). */
export function capacityHint(courts: CourtSlots[], desktop: boolean): string {
  const tap = desktop ? 'Click' : 'Tap';
  const capacities = [...new Set(courts.map((c) => c.capacity))];
  if (capacities.length === 0) return '';
  if (capacities.length > 1) {
    return `Courts fit different numbers of players. ${tap} a time to book 1 spot.`;
  }
  const [capacity] = capacities;
  if (capacity <= 1) {
    return `Each court is booked as a whole — one booking takes the court. ${tap} a time to book it.`;
  }
  return desktop
    ? `Each court fits ${capacity} players. Click a time to book 1 spot. Dots show how many players have booked.`
    : `Each court fits ${capacity} players. Tap a time to book 1 spot.`;
}

/** "2 of 4 booked" (shared spots) or "Whole court" (capacity 1). */
export function fullnessText(bookedCount: number, capacity: number): string {
  return capacity <= 1 ? 'Whole court' : `${bookedCount} of ${capacity} booked`;
}

/** "You + 2 others · 1 spot left" — counts only, never names (Rule 8, privacy). */
export function playersText(
  bookedCount: number,
  capacity: number,
  { withSpotsLeft = false }: { withSpotsLeft?: boolean } = {},
): string {
  if (capacity <= 1) return 'Whole court';
  const others = Math.max(0, bookedCount - 1);
  const base =
    others === 0 ? 'Just you so far' : `You + ${others} ${others === 1 ? 'other' : 'others'}`;
  if (!withSpotsLeft) return base;
  const left = Math.max(0, capacity - bookedCount);
  return `${base} · ${left === 0 ? 'full' : `${plural(left, 'spot')} left`}`;
}

/** Spots still open in a booking's slot (0 for whole courts). */
export function spotsLeftOf(booking: Pick<Booking, 'booked_count' | 'capacity'>): number {
  return Math.max(0, booking.capacity - booking.booked_count);
}

/* ───────────────────────────── Quota ───────────────────────────── */

export interface QuotaSummary {
  /** Bookings allowed per day for this sport (per_sport) or per court (per_court). */
  limit: number;
  /** Left for this sport (per_sport) or on the court with the most left (per_court). */
  remaining: number;
  scope: Quota['quota_scope'];
  /** Nothing more can be booked for this sport on that day. */
  usedUp: boolean;
}

/** Quota for one sport. For `per_court`, pass the sport's court ids so other sports are ignored. */
export function quotaFor(
  quota: Quota | undefined,
  sportId: number | undefined,
  venueIds: number[] = [],
): QuotaSummary | null {
  if (!quota || sportId === undefined) return null;
  const sport = quota.sports.find((s) => s.sport_id === sportId);
  if (!sport) return null;
  if (quota.quota_scope === 'per_court') {
    const courts = quota.venues.filter((v) => venueIds.includes(v.venue_id));
    const remaining = courts.length ? Math.max(...courts.map((v) => v.remaining)) : sport.limit;
    return { limit: sport.limit, remaining, scope: 'per_court', usedUp: remaining === 0 };
  }
  return {
    limit: sport.limit,
    remaining: sport.remaining,
    scope: 'per_sport',
    usedUp: sport.remaining === 0,
  };
}

/** Remaining bookings for a booking's sport/court on its day, as the server counts them. */
export function remainingFor(
  quota: Quota | undefined,
  booking: Booking,
): { remaining: number; limit: number } | null {
  if (!quota || quota.date !== booking.booking_date) return null;
  if (quota.quota_scope === 'per_court') {
    const venue = quota.venues.find((v) => v.venue_id === booking.venue_id);
    return venue ? { remaining: venue.remaining, limit: venue.limit } : null;
  }
  const sport = quota.sports.find((s) => s.sport_id === booking.sport_id);
  return sport ? { remaining: sport.remaining, limit: sport.limit } : null;
}

/** Main quota line (S05/SD01): "You can book 2 more today" / "You've used your 2 bookings today". */
export function quotaLine(summary: QuotaSummary, when: string): string {
  if (summary.usedUp) {
    return summary.scope === 'per_court'
      ? `You've used your bookings on every court ${when}`
      : `You've used your ${plural(summary.limit, 'booking')} ${when}`;
  }
  return summary.scope === 'per_court'
    ? `You can book ${plural(summary.limit, 'spot')} per court ${when}`
    : `You can book ${summary.remaining} more ${when}`;
}

/** "Up to 2 bookings a day" (Good to know, SD01). */
export function dailyLimitRule(summary: QuotaSummary): string {
  return summary.scope === 'per_court'
    ? `Up to ${plural(summary.limit, 'booking')} per court a day`
    : `Up to ${plural(summary.limit, 'booking')} a day`;
}

/* ───────────────────────────── Confirm sheet lines (S06 / SD02) ───────────────────────────── */

export interface ConfirmLines {
  /** "You'll take the last spot." — only when literally true. */
  lastSpot: boolean;
  arrive: string;
  cancel: string;
  quota: string | null;
}

export function confirmLines({
  slot,
  settings,
  serverNow,
  quota,
  when,
}: {
  slot: Slot;
  settings: PublicSettings;
  /** Server-anchored "now" in ms. */
  serverNow: number;
  quota: QuotaSummary | null;
  /** "today" or "on Sat, 12 Dec". */
  when: string;
}): ConfirmLines {
  const start = ts(slot.start);
  // Staff can mark a no-show (and so free the spot) from start + no_show_after_mins (Rule 9).
  // "Arrive by" uses no_show_after_mins on purpose, not walk_in_cutoff_mins (which only limits
  // late booking); the S06/SD01 numbers show the same (2:00 slot → 2:10 PM).
  const arriveBy = start + settings.no_show_after_mins * MINUTE_MS;
  const arrive =
    serverNow < arriveBy
      ? `Arrive by ${formatTime(arriveBy)}, or staff may give your spot to someone else.`
      : 'This game has already started — go to the court straight away.';

  let cancel: string;
  if (!settings.enable_self_cancellation) {
    cancel =
      'Cancelling is turned off by the sports office right now, so only book if you can come.';
  } else if (settings.self_cancel_cutoff_mins === 0 && serverNow < start) {
    cancel = `Changed your mind? Cancel free any time before ${formatTime(start)}.`;
  } else {
    const cancelUntil = start - settings.self_cancel_cutoff_mins * MINUTE_MS;
    cancel =
      serverNow <= cancelUntil
        ? `Changed your mind? Cancel free until ${formatTime(cancelUntil)}.`
        : `Tapped by mistake? You can undo it within ${SELF_CANCEL_GRACE_MINS} minutes.`;
  }

  let quotaText: string | null = null;
  if (quota) {
    const where = quota.scope === 'per_court' ? ' on this court' : '';
    quotaText =
      quota.limit === 1
        ? `This uses your 1 booking${where} ${when}.`
        : `This uses 1 of your ${quota.limit} bookings${where} ${when}.`;
  }

  return {
    lastSpot: slot.state === 'last' && slot.capacity > 1 && slot.spots_left === 1,
    arrive,
    cancel,
    quota: quotaText,
  };
}

/* ───────────────────────────── Self-cancel (Rule 6) ───────────────────────────── */

export interface CancelInfo {
  /** The Cancel button may be shown. */
  canCancel: boolean;
  /** Self-cancellation is switched on in settings. */
  enabled: boolean;
  /**
   * Free cancellation ends (start − cutoff) in ms; null when self-cancel is off. With a cutoff of
   * 0 this equals the start, and cancelling is allowed only strictly before it.
   */
  cancelUntil: number | null;
  /** The cutoff is 0: "any time before the start" (exactly at the start is too late). */
  untilStart: boolean;
  /** End of the 3-minute grace window in ms (created_at + 3 min, capped at end_time). */
  undoUntil: number;
  /** Only the grace window is still open (the normal cutoff has passed). */
  graceOnly: boolean;
}

/**
 * Rule 6: cancel while `now < start` AND `start − now >= cutoff` (cutoff 0 = any time strictly
 * before the start), or within 3 minutes of `created_at` while `now < end_time` (covers walk-in
 * misclicks too). Mirrors the server; the server still has the last word
 * (400 CANCELLATION_WINDOW_CLOSED, e.g. when staff changed the booking first).
 */
export function cancelInfo(
  booking: Booking,
  settings: PublicSettings,
  serverNow: number,
): CancelInfo {
  const start = ts(booking.start_time);
  const end = ts(booking.end_time);
  const enabled = settings.enable_self_cancellation;
  const cancelUntil = enabled ? start - settings.self_cancel_cutoff_mins * MINUTE_MS : null;
  const undoUntil = Math.min(ts(booking.created_at) + SELF_CANCEL_GRACE_MINS * MINUTE_MS, end);
  const byCutoff = cancelUntil !== null && serverNow < start && serverNow <= cancelUntil;
  const byGrace = serverNow <= undoUntil && serverNow < end;
  const canCancel = enabled && booking.status === 'CONFIRMED' && (byCutoff || byGrace);
  return {
    canCancel,
    enabled,
    cancelUntil,
    untilStart: enabled && settings.self_cancel_cutoff_mins === 0,
    undoUntil,
    graceOnly: canCancel && !byCutoff,
  };
}

/** Milliseconds of Undo right after booking (server timestamps only, so no clock skew). */
export function undoWindowMs(booking: Booking): number {
  const created = ts(booking.created_at);
  const until = Math.min(
    created + SELF_CANCEL_GRACE_MINS * MINUTE_MS,
    ts(booking.end_time),
    booking.undo_until ? ts(booking.undo_until) : Infinity,
  );
  return Math.max(0, until - created);
}

/* ───────────────────────────── Invite friends deep link ───────────────────────────── */

export interface DeepLink {
  sportId: number;
  venueId: number;
  start: string;
  /** IST date of the linked slot. */
  date: IsoDate;
  key: string;
}

/** Sport id from `?sport=` (also kept on its own after a chip is picked). */
export function parseSportParam(params: URLSearchParams): number | undefined {
  return positiveInt(params.get('sport'));
}

/** A plain positive integer ("2"), nothing else ("2.5", "1e2", " 3", "-1" are rejected). */
function positiveInt(raw: string | null): number | undefined {
  if (raw === null || !/^\d{1,9}$/.test(raw)) return undefined;
  const value = Number(raw);
  return value > 0 ? value : undefined;
}

/** ISO 8601 date-time with a UTC offset, e.g. `2026-12-11T17:00:00+05:30`. */
const ISO_WITH_OFFSET = /^\d{4}-\d{2}-\d{2}T\d{2}:\d{2}(:\d{2}(\.\d+)?)?(Z|[+-]\d{2}:?\d{2})$/;

/**
 * The written calendar day and clock time exist (no 30 February, no 25:00). `Date.parse` rolls
 * such values over to another day instead of refusing them.
 */
function isRealDateTime(value: string): boolean {
  const [y, mo, d, h, mi, s = 0] = value.match(/\d+/g)!.slice(0, 6).map(Number);
  const day = new Date(Date.UTC(y, mo - 1, d));
  return (
    day.getUTCFullYear() === y &&
    day.getUTCMonth() === mo - 1 &&
    day.getUTCDate() === d &&
    h <= 23 &&
    mi <= 59 &&
    s <= 59
  );
}

/** `/book?sport=<id>&venue=<id>&start=<iso>` → DeepLink (null when incomplete or invalid). */
export function parseDeepLink(params: URLSearchParams): DeepLink | null {
  const sportId = parseSportParam(params);
  const venueId = positiveInt(params.get('venue'));
  // A raw "+" in a pasted link arrives as a space: put the offset sign back.
  const start = params
    .get('start')
    ?.trim()
    .replace(/ (\d{2}:?\d{2})$/, '+$1');
  if (sportId === undefined || venueId === undefined) return null;
  if (!start || !ISO_WITH_OFFSET.test(start) || Number.isNaN(ts(start))) return null;
  if (!isRealDateTime(start)) return null;
  return {
    sportId,
    venueId,
    start,
    date: toIstDateString(start),
    key: `${sportId}|${venueId}|${ts(start)}`,
  };
}

export function invitePath(sportId: number, venueId: number, start: string): string {
  const params = new URLSearchParams({ sport: String(sportId), venue: String(venueId), start });
  return `/book?${params.toString()}`;
}

/**
 * Share text: "I booked Badminton · Court 2 for Fri 11 Dec at 5:00 PM. Book your own spot:" (the
 * link follows). The day is written out, never "today", because friends may read it on another
 * day, and the sport is named because many apps drop the share title.
 */
export function inviteText(sportName: string, courtName: string, start: string): string {
  return `I booked ${sportName} · ${courtName} for ${formatDate(start)} at ${formatTime(start)}. Book your own spot:`;
}

/* ───────────────────────────── Notices (banner above the grid) ───────────────────────────── */

export interface Notice {
  id: string;
  /** 'link' = explains an Invite friends link; 'booking' = a booking attempt failed. */
  source: 'link' | 'booking';
  tone: 'info' | 'success' | 'warn' | 'danger';
  title: string;
  text?: string;
  /** Add a "See my bookings" link. */
  myBookingsLink?: boolean;
  /** SLOT_UNAVAILABLE: add the block reason from the refreshed grid when there is one. */
  closedSlot?: { venueId: number; start: string };
}

/** Why a linked slot can't be booked (an Invite friends link opened on a non-bookable slot). */
export function linkNotice(
  court: CourtSlots,
  slot: Slot,
  quota: QuotaSummary | null,
): Notice | null {
  const at = `${court.name} at ${formatTime(slot.start)}`;
  const base = { id: `link-${slotKey(court.venue_id, slot.start)}`, source: 'link' } as const;
  switch (slot.state) {
    case 'open':
    case 'last':
      return null;
    case 'mine':
      return {
        ...base,
        tone: 'success',
        title: "You're already in this game",
        text: `You have a spot on ${at}.`,
        myBookingsLink: true,
      };
    case 'full':
      return {
        ...base,
        tone: 'warn',
        title: 'This time is full now',
        text:
          court.capacity <= 1
            ? `${at} is already booked. Pick another time below.`
            : `All ${court.capacity} spots on ${at} are booked. Pick another time below.`,
      };
    case 'blocked':
      return {
        ...base,
        tone: 'warn',
        title: 'This time is closed now.',
        text: `The sports office closed ${at}${slot.block_reason ? ` for “${slot.block_reason}”` : ''}. Pick another time below.`,
      };
    case 'limit':
      return {
        ...base,
        tone: 'warn',
        title: "You've used your bookings for today",
        text:
          quota?.scope === 'per_court'
            ? `So you can't book ${at}. Try another court, or book again tomorrow.`
            : `So you can't book ${at}. You can book again tomorrow.`,
      };
    case 'past':
    default:
      return { ...base, tone: 'info', title: LINK_GONE };
  }
}

/** Invite link to a time that is over, on another day, or on a closed court. */
export const LINK_GONE = "That time isn't available any more — here are today's times.";

let noticeCounter = 0;

/**
 * Booking errors that change what the grid shows (error-handling.md "UI Copy for Errors"): close
 * the sheet, show this banner above the grid and refetch. Anything else (network, server…)
 * returns null and stays inside the sheet so the student can retry.
 */
export function bookingErrorNotice(error: unknown, court: CourtSlots, slot: Slot): Notice | null {
  if (!isApiError(error)) return null;
  noticeCounter += 1;
  const id = `booking-${error.code}-${noticeCounter}`;
  const time = formatTime(slot.start);
  const base = { id, source: 'booking' } as const;
  switch (error.code) {
    case 'SLOT_FULL':
      return {
        ...base,
        tone: 'warn',
        title: messageForCode('SLOT_FULL'),
        text:
          court.capacity > 1
            ? `Someone booked the last ${time} spot on ${court.name} a moment ago. The times below are up to date — pick another one.`
            : `Someone booked ${court.name} at ${time} a moment ago. The times below are up to date — pick another one.`,
      };
    case 'SLOT_UNAVAILABLE':
      return {
        ...base,
        tone: 'warn',
        title: messageForCode('SLOT_UNAVAILABLE'),
        text: closedSentence(court, slot, blockReasonOf(error)),
        closedSlot: { venueId: court.venue_id, start: slot.start },
      };
    case 'ALREADY_BOOKED_THIS_SLOT':
      return {
        ...base,
        tone: 'info',
        title: messageForCode('ALREADY_BOOKED_THIS_SLOT'),
        myBookingsLink: true,
      };
    case 'QUOTA_EXCEEDED':
      return {
        ...base,
        tone: 'warn',
        title: messageForCode('QUOTA_EXCEEDED'),
        text: 'The times now show “Limit reached”. You can book again tomorrow.',
      };
    case 'INVALID_WINDOW':
      return {
        ...base,
        tone: 'warn',
        title: messageForCode('INVALID_WINDOW'),
        text: 'Pick a later time below.',
      };
    case 'ACCOUNT_UNVERIFIED':
      return { ...base, tone: 'danger', title: getErrorMessage(error) };
    default:
      return null;
  }
}

/** `details.block_reason` of a `409 SLOT_UNAVAILABLE` from `POST /bookings` (#51), if any. */
function blockReasonOf(error: ApiError): string | null {
  const details = error.details;
  if (details && typeof details === 'object' && 'block_reason' in details) {
    const reason = details.block_reason;
    return typeof reason === 'string' && reason ? reason : null;
  }
  return null;
}

function closedSentence(court: CourtSlots, slot: Slot, reason: string | null): string {
  const at = `${court.name} at ${formatTime(slot.start)}`;
  return reason
    ? `The sports office closed ${at} for “${reason}”. Pick another time below.`
    : `${at} can't be booked any more. Pick another time below.`;
}

/** Prefers the block reason from the refreshed grid (it is the latest word) over the error's. */
export function closedText(notice: Notice, grid: SlotGrid | undefined): string | undefined {
  if (!notice.closedSlot) return notice.text;
  const found = findSlot(grid, notice.closedSlot.venueId, notice.closedSlot.start);
  const reason = found?.slot.block_reason;
  if (!found || !reason) return notice.text;
  return closedSentence(found.court, found.slot, reason);
}

/**
 * Sentence for a failed self-cancel or Undo. `CANCELLATION_WINDOW_CLOSED` gets the short wording
 * students read here; every other code uses the shared copy (error-handling.md).
 */
export function cancelErrorMessage(error: unknown): string {
  if (isApiError(error, 'CANCELLATION_WINDOW_CLOSED')) {
    return "It's too late to cancel this booking yourself.";
  }
  return getErrorMessage(error);
}
