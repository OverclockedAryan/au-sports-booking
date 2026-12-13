/**
 * Block courts: the form draft, its validation, the API body, grouping of block rows into the
 * "Coming up" cards, and the plain-language labels used on AD04 / AM07–AM09.
 */
import { isApiError } from '@/lib/api/client';
import { getErrorMessage } from '@/lib/api/errors';
import type {
  Block,
  BlockConflict,
  BlockInput,
  BlockPreview,
  BlockScope,
  Weekday,
} from '@/lib/api/types';
import {
  addDays,
  formatTime,
  hhmmToMinutes,
  istDateTime,
  istWeekday,
  minutesToHhmm,
  toIstTimeString,
} from '@/lib/time';

/* ───────────────────────────── Weekdays ───────────────────────────── */

export const WEEKDAYS: ReadonlyArray<{
  value: Weekday;
  short: string;
  letter: string;
  long: string;
}> = [
  { value: 0, short: 'Mon', letter: 'M', long: 'Monday' },
  { value: 1, short: 'Tue', letter: 'T', long: 'Tuesday' },
  { value: 2, short: 'Wed', letter: 'W', long: 'Wednesday' },
  { value: 3, short: 'Thu', letter: 'T', long: 'Thursday' },
  { value: 4, short: 'Fri', letter: 'F', long: 'Friday' },
  { value: 5, short: 'Sat', letter: 'S', long: 'Saturday' },
  { value: 6, short: 'Sun', letter: 'S', long: 'Sunday' },
];

export function weekdayOf(date: string): Weekday {
  return istWeekday(istDateTime(date, '12:00')) as Weekday;
}

/** "Mon, Wed and Fri" · "every day" · "weekdays". */
export function weekdaysPhrase(days: readonly Weekday[]): string {
  const sorted = [...new Set(days)].sort();
  if (sorted.length === 7) return 'every day';
  if (sorted.length === 5 && sorted.every((d, i) => d === i)) return 'weekdays';
  const names = sorted.map((d) => WEEKDAYS[d].short);
  return names.length <= 1
    ? (names[0] ?? '')
    : `${names.slice(0, -1).join(', ')} and ${names.at(-1)}`;
}

/* ───────────────────────────── Labels ───────────────────────────── */

const MONTHS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];

/** "30 Apr 2027" for a `YYYY-MM-DD` date. */
export function longShortDate(date: string): string {
  const [y, m, d] = date.split('-').map(Number);
  return `${d} ${MONTHS[m - 1]} ${y}`;
}

/** "15, 17 and 19 Dec" · "30 Dec and 2 Jan" · "8 days between 15 Dec and 30 Jan". */
export function listShortDates(dates: readonly string[]): string {
  const sorted = [...new Set(dates)].sort();
  if (sorted.length === 0) return '';
  const part = (date: string) => {
    const [, m, d] = date.split('-').map(Number);
    return { day: d, month: MONTHS[m - 1] };
  };
  if (sorted.length > 5) {
    const a = part(sorted[0]);
    const b = part(sorted[sorted.length - 1]);
    return `${sorted.length} days between ${a.day} ${a.month} and ${b.day} ${b.month}`;
  }
  const items = sorted.map(part);
  const words = items.map((item, i) =>
    i === items.length - 1 || items[i + 1].month !== item.month
      ? `${item.day} ${item.month}`
      : String(item.day),
  );
  return words.length === 1 ? words[0] : `${words.slice(0, -1).join(', ')} and ${words.at(-1)}`;
}

/** "Aarav Patel" → "Aarav P." */
export function shortName(fullName: string): string {
  const parts = fullName.trim().split(/\s+/);
  // First code point, so an emoji or astral letter is never cut in half.
  const initial = String.fromCodePoint(parts[parts.length - 1].codePointAt(0) ?? 0x3f);
  return parts.length > 1 ? `${parts[0]} ${initial}.` : parts[0];
}

/** "Aarav P., Neha S., Kabir M. and 2 more" */
export function namesPhrase(names: readonly string[], max = 3): string {
  const unique = [...new Set(names)].map(shortName);
  if (unique.length <= max) {
    return unique.length <= 1
      ? (unique[0] ?? '')
      : `${unique.slice(0, -1).join(', ')} and ${unique.at(-1)}`;
  }
  return `${unique.slice(0, max).join(', ')} and ${unique.length - max} more`;
}

/** "4:00 – 6:00 PM" (one AM/PM when both match) for two ISO timestamps. */
export function compactRange(startIso: string, endIso: string): string {
  const a = formatTime(startIso);
  const b = formatTime(endIso);
  const [aTime, aMer] = a.split(' ');
  const [, bMer] = b.split(' ');
  return aMer === bMer ? `${aTime} – ${b}` : `${a} – ${b}`;
}

/** Same as `compactRange` for `HH:MM` wall-clock times. */
export function compactHhmmRange(start: string, end: string): string {
  const day = '2026-01-01';
  return compactRange(istDateTime(day, start), istDateTime(day, end));
}

/**
 * When the clash check says the block can't be saved (it overlaps another block), the button says
 * why instead: 'Overlaps the "Practice" block' / "Overlaps 3 other blocks".
 */
export function conflictButtonLabel(conflicts: readonly BlockConflict[]): string {
  if (conflicts.length === 0) return "These times can't be blocked";
  const reasons = [...new Set(conflicts.map((c) => c.reason))];
  if (reasons.length === 1) return `Overlaps the “${reasons[0]}” block`;
  return `Overlaps ${conflicts.length} other blocks`;
}

/** The preview says saving would be refused (`can_create` / `can_update` false, or overlaps). */
export function previewRefuses(
  preview:
    { can_create?: boolean; can_update?: boolean; block_conflicts: BlockConflict[] } | undefined,
): boolean {
  if (!preview) return false;
  return (
    preview.can_create === false ||
    preview.can_update === false ||
    preview.block_conflicts.length > 0
  );
}

/** The outcome-named button: "Block & cancel 5 bookings" or "Block court(s)" when nobody booked. */
export function blockButtonLabel(preview: BlockPreview | undefined, courtCount: number): string {
  if (preview && previewRefuses(preview)) return conflictButtonLabel(preview.block_conflicts);
  const count = preview?.affected_bookings_count ?? 0;
  if (count > 0) return `Block & cancel ${count} ${count === 1 ? 'booking' : 'bookings'}`;
  return courtCount > 1 ? 'Block courts' : 'Block court';
}

/** "max 6 months" for the series limit in days (183 → 6 months). */
export function seriesLimitLabel(days: number): string {
  if (days >= 60) return `${Math.round(days / 30.4)} months`;
  if (days % 7 === 0) return `${days / 7} weeks`;
  return `${days} days`;
}

/* ───────────────────────────── Draft ───────────────────────────── */

export interface BlockDraft {
  venueIds: number[];
  firstDay: string;
  start: string;
  end: string;
  repeat: boolean;
  weekdays: Weekday[];
  until: string;
  reason: string;
}

export interface BlockRules {
  today: string;
  maxSeriesDays: number;
  granularity: number;
  opening: string;
  closing: string;
}

export function initialDraft(rules: BlockRules): BlockDraft {
  const open = hhmmToMinutes(rules.opening);
  const close = hhmmToMinutes(rules.closing);
  const start = Math.min(Math.max(16 * 60, open), Math.max(open, close - 60));
  return {
    venueIds: [],
    firstDay: rules.today,
    start: minutesToHhmm(start),
    end: minutesToHhmm(Math.min(start + 60, close)),
    repeat: false,
    weekdays: [weekdayOf(rules.today)],
    until: addDays(rules.today, 27),
    reason: '',
  };
}

export interface DraftErrors {
  courts?: string;
  firstDay?: string;
  times?: string;
  weekdays?: string;
  until?: string;
  reason?: string;
}

export function lastAllowedDay(draft: Pick<BlockDraft, 'firstDay'>, rules: BlockRules): string {
  return addDays(draft.firstDay, rules.maxSeriesDays - 1);
}

/** Problems that stop a preview (everything but the reason) plus the reason for saving. */
export function validateDraft(draft: BlockDraft, rules: BlockRules): DraftErrors {
  const errors: DraftErrors = {};
  if (draft.venueIds.length === 0) errors.courts = 'Pick at least one court.';
  if (!draft.firstDay) errors.firstDay = 'Pick the first day.';
  else if (draft.firstDay < rules.today) errors.firstDay = "The first day can't be in the past.";
  if (!draft.start || !draft.end) errors.times = 'Pick a start and an end time.';
  else if (hhmmToMinutes(draft.start) >= hhmmToMinutes(draft.end)) {
    errors.times = 'The end time must be after the start time.';
  } else if (
    hhmmToMinutes(draft.start) % rules.granularity !== 0 ||
    hhmmToMinutes(draft.end) % rules.granularity !== 0
  ) {
    errors.times = `Use ${rules.granularity}-minute steps (for example 4:00 or 4:${rules.granularity}).`;
  }
  if (draft.repeat) {
    if (draft.weekdays.length === 0) errors.weekdays = 'Pick at least one day of the week.';
    if (!draft.until) errors.until = 'Pick the last day.';
    else if (draft.firstDay && draft.until < draft.firstDay) {
      errors.until = 'The last day must be after the first day.';
    } else if (draft.firstDay && draft.until > lastAllowedDay(draft, rules)) {
      errors.until = `Up to ${seriesLimitLabel(rules.maxSeriesDays)} ahead. Pick an earlier day.`;
    }
  }
  if (!draft.reason.trim()) errors.reason = 'Write the reason students will see.';
  return errors;
}

/** True when the courts, days and times are complete enough for a clash check. */
export function canPreview(errors: DraftErrors): boolean {
  return !errors.courts && !errors.firstDay && !errors.times && !errors.weekdays && !errors.until;
}

export function toBlockInput(draft: BlockDraft): BlockInput {
  const base = {
    venue_ids: [...draft.venueIds].sort((a, b) => a - b),
    start_time: draft.start,
    end_time: draft.end,
    reason: draft.reason.trim(),
  };
  return draft.repeat
    ? {
        ...base,
        recurrence: {
          weekdays: [...draft.weekdays].sort(),
          from_date: draft.firstDay,
          to_date: draft.until,
        },
      }
    : { ...base, dates: [draft.firstDay] };
}

/* ───────────────────────────── Grouping rows into cards ───────────────────────────── */

export interface BlockGroup {
  key: string;
  rows: Block[];
  /** Rows of the next day the group covers (one per court). */
  nextRows: Block[];
  courts: Array<{ venueId: number; sport: string; name: string }>;
  dates: string[];
  start: string;
  end: string;
  reason: string;
  groupId: string | null;
  isSeries: boolean;
  weekdays: Weekday[];
  until: string;
  /** Undefined when the API doesn't send the count. */
  cancelledStudents: number | undefined;
}

/**
 * One card per recurrence group (or per one-off block), split further if a single day of the
 * series was edited to a different time or reason.
 */
export function groupBlocks(blocks: readonly Block[]): BlockGroup[] {
  const groups = new Map<string, Block[]>();
  for (const block of blocks) {
    const start = toIstTimeString(block.start_time);
    const end = toIstTimeString(block.end_time);
    const key = block.recurrence_group_id
      ? `${block.recurrence_group_id}|${start}|${end}|${block.reason}`
      : block.id;
    groups.set(key, [...(groups.get(key) ?? []), block]);
  }
  return [...groups.entries()]
    .map(([key, rows]) => {
      const sorted = [...rows].sort(
        (a, b) => Date.parse(a.start_time) - Date.parse(b.start_time) || a.venue_id - b.venue_id,
      );
      const dates = [...new Set(sorted.map((r) => r.block_date))].sort();
      const courts = new Map<number, { venueId: number; sport: string; name: string }>();
      for (const r of sorted) {
        courts.set(r.venue_id, { venueId: r.venue_id, sport: r.sport_name, name: r.venue_name });
      }
      const counts = sorted
        .map((r) => r.cancelled_students_count)
        .filter((n): n is number => n !== undefined);
      return {
        key,
        rows: sorted,
        nextRows: sorted.filter((r) => r.block_date === dates[0]),
        courts: [...courts.values()],
        dates,
        start: toIstTimeString(sorted[0].start_time),
        end: toIstTimeString(sorted[0].end_time),
        reason: sorted[0].reason,
        groupId: sorted[0].recurrence_group_id,
        isSeries: dates.length > 1,
        weekdays: [...new Set(dates.map(weekdayOf))].sort(),
        until: dates[dates.length - 1],
        cancelledStudents: counts.length ? counts.reduce((a, b) => a + b, 0) : undefined,
      };
    })
    .sort((a, b) => Date.parse(a.rows[0].start_time) - Date.parse(b.rows[0].start_time));
}

/** "Badminton · Court 1, Court 2" (sports separated by " · "). */
export function courtsLabel(courts: BlockGroup['courts']): string {
  const bySport = new Map<string, string[]>();
  for (const c of courts) bySport.set(c.sport, [...(bySport.get(c.sport) ?? []), c.name]);
  return [...bySport.entries()]
    .map(([sport, names]) => `${sport} · ${names.join(', ')}`)
    .join(' · ');
}

/* ───────────────────────────── Errors ───────────────────────────── */

/**
 * Error text for block requests. The server's copy is already plain for overlaps (409
 * SLOT_UNAVAILABLE), bad ranges and validation; the generic copy would lose the detail.
 */
export function blockErrorText(error: unknown): string {
  if (
    isApiError(error) &&
    ['SLOT_UNAVAILABLE', 'INVALID_BLOCK_RANGE', 'VALIDATION_ERROR'].includes(error.code) &&
    error.message
  ) {
    return error.message;
  }
  return getErrorMessage(error);
}

/** Which rows/scope an edit or a removal sends for a card (see blockModel.groupBlocks). */
export function targetsFor(
  group: BlockGroup,
  choice: 'day' | 'all',
): { ids: string[]; scope: BlockScope } {
  if (choice === 'all' || !group.isSeries) {
    return group.groupId
      ? { ids: [group.rows[0].id], scope: 'series' }
      : { ids: group.rows.map((r) => r.id), scope: 'single' };
  }
  return { ids: group.nextRows.map((r) => r.id), scope: 'single' };
}
