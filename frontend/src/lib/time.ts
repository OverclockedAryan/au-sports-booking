/**
 * IST (Asia/Kolkata) date/time helpers.
 *
 * The API sends timestamps as ISO 8601 strings with an offset (e.g. `2026-12-11T14:00:00+05:30`)
 * and dates as `YYYY-MM-DD`. The slot grid must use the server's clock (`server_time` in API
 * responses), never the device clock, to decide what is past / now.
 * IST has no daylight saving, so a fixed +05:30 offset is safe.
 */

export const IST_TIME_ZONE = 'Asia/Kolkata';
export const IST_OFFSET_MINUTES = 330;

const MINUTE_MS = 60_000;

type DateInput = string | number | Date;

function toDate(value: DateInput): Date {
  return value instanceof Date ? value : new Date(value);
}

function pad(n: number): string {
  return String(n).padStart(2, '0');
}

/** Shift a Date so its UTC fields read as IST wall-clock fields. */
function istFields(value: DateInput) {
  const shifted = new Date(toDate(value).getTime() + IST_OFFSET_MINUTES * MINUTE_MS);
  return {
    year: shifted.getUTCFullYear(),
    month: shifted.getUTCMonth() + 1,
    day: shifted.getUTCDate(),
    hours: shifted.getUTCHours(),
    minutes: shifted.getUTCMinutes(),
    /** 0 = Monday … 6 = Sunday (same convention as the API's `weekdays`). */
    weekday: (shifted.getUTCDay() + 6) % 7,
  };
}

/** `YYYY-MM-DD` of the given instant in IST. */
export function toIstDateString(value: DateInput = Date.now()): string {
  const f = istFields(value);
  return `${f.year}-${pad(f.month)}-${pad(f.day)}`;
}

/** `HH:MM` (24h) of the given instant in IST. */
export function toIstTimeString(value: DateInput): string {
  const f = istFields(value);
  return `${pad(f.hours)}:${pad(f.minutes)}`;
}

/** Weekday of the given instant in IST: 0 = Monday … 6 = Sunday. */
export function istWeekday(value: DateInput): number {
  return istFields(value).weekday;
}

/** Build an ISO timestamp for an IST wall-clock time: `istDateTime('2026-12-11', '14:00')`. */
export function istDateTime(date: string, hhmm: string): string {
  return `${date}T${hhmm.length === 5 ? `${hhmm}:00` : hhmm}+05:30`;
}

/** Add whole days to a `YYYY-MM-DD` date string. */
export function addDays(date: string, days: number): string {
  const d = new Date(`${date}T00:00:00Z`);
  d.setUTCDate(d.getUTCDate() + days);
  return d.toISOString().slice(0, 10);
}

/**
 * `YYYY-MM-DD` plus whole calendar months, clamped to the month's last day (31 Aug + 6 = 28 Feb,
 * 29 Feb in a leap year): the rule the API uses for `verified_until` (ADR-012).
 */
export function addMonths(date: string, months: number): string {
  const [year, month, day] = date.split('-').map(Number);
  const index = month - 1 + months;
  const y = year + Math.floor(index / 12);
  const m = (((index % 12) + 12) % 12) + 1;
  const lastDay = new Date(Date.UTC(y, m, 0)).getUTCDate();
  return `${y}-${pad(m)}-${pad(Math.min(day, lastDay))}`;
}

export function addMinutes(value: DateInput, minutes: number): Date {
  return new Date(toDate(value).getTime() + minutes * MINUTE_MS);
}

/** Whole minutes from `a` to `b` (positive if b is later). */
export function minutesBetween(a: DateInput, b: DateInput): number {
  return Math.round((toDate(b).getTime() - toDate(a).getTime()) / MINUTE_MS);
}

/** Minutes since midnight for an `HH:MM` string. */
export function hhmmToMinutes(hhmm: string): number {
  const [h = '0', m = '0'] = hhmm.split(':');
  return Number(h) * 60 + Number(m);
}

export function minutesToHhmm(total: number): string {
  return `${pad(Math.floor(total / 60))}:${pad(total % 60)}`;
}

const timeFormatter = new Intl.DateTimeFormat('en-US', {
  timeZone: IST_TIME_ZONE,
  hour: 'numeric',
  minute: '2-digit',
  hour12: true,
});

const shortTimeFormatter = new Intl.DateTimeFormat('en-US', {
  timeZone: IST_TIME_ZONE,
  hour: 'numeric',
  hour12: true,
});

const dateFormatter = new Intl.DateTimeFormat('en-GB', {
  timeZone: IST_TIME_ZONE,
  weekday: 'short',
  day: 'numeric',
  month: 'short',
});

const longDateFormatter = new Intl.DateTimeFormat('en-GB', {
  timeZone: IST_TIME_ZONE,
  day: 'numeric',
  month: 'long',
  year: 'numeric',
});

/** "2:00 PM" */
export function formatTime(value: DateInput): string {
  return timeFormatter.format(toDate(value));
}

/** "2 PM" when on the hour, otherwise "2:30 PM" (compact grid labels). */
export function formatTimeShort(value: DateInput): string {
  const d = toDate(value);
  return istFields(d).minutes === 0 ? shortTimeFormatter.format(d) : timeFormatter.format(d);
}

/** "2:00 – 3:00 PM" style range. */
export function formatTimeRange(start: DateInput, end: DateInput): string {
  return `${formatTime(start)} – ${formatTime(end)}`;
}

/** Accepts an ISO timestamp or a `YYYY-MM-DD` date. "Fri, 11 Dec" */
export function formatDate(value: DateInput): string {
  const d = typeof value === 'string' && value.length === 10 ? istDateTime(value, '12:00') : value;
  return dateFormatter.format(toDate(d));
}

/** "11 December 2026" */
export function formatLongDate(value: DateInput): string {
  const d = typeof value === 'string' && value.length === 10 ? istDateTime(value, '12:00') : value;
  return longDateFormatter.format(toDate(d));
}

const dayHeadingFormatter = new Intl.DateTimeFormat('en-GB', {
  timeZone: IST_TIME_ZONE,
  weekday: 'long',
  day: 'numeric',
  month: 'long',
});

const shortDateFormatter = new Intl.DateTimeFormat('en-GB', {
  timeZone: IST_TIME_ZONE,
  day: 'numeric',
  month: 'short',
  year: 'numeric',
});

/** Accepts an ISO timestamp or a `YYYY-MM-DD` date. "Friday 11 December" (staff page headings). */
export function formatDayHeading(value: DateInput): string {
  const d = typeof value === 'string' && value.length === 10 ? istDateTime(value, '12:00') : value;
  return dayHeadingFormatter.format(toDate(d));
}

/** Accepts an ISO timestamp or a `YYYY-MM-DD` date. "30 Jun 2027" */
export function formatShortDate(value: DateInput): string {
  const d = typeof value === 'string' && value.length === 10 ? istDateTime(value, '12:00') : value;
  return shortDateFormatter.format(toDate(d));
}
