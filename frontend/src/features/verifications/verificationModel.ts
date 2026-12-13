import type { AdminStudent, RejectionCode, UserListParams } from '@/lib/api/types';
import { addMonths, formatDate, formatTime, minutesBetween, toIstDateString } from '@/lib/time';

/** "Expiring soon" window. TODO(contract): could default to the expiry_reminder_days setting. */
export const EXPIRING_SOON_DAYS = 30;

export type FilterId = 'waiting' | 'approved' | 'rejected' | 'expired' | 'expiring';

export const FILTERS: ReadonlyArray<{ id: FilterId; label: string; params: UserListParams }> = [
  { id: 'waiting', label: 'Waiting', params: { status: 'PENDING' } },
  { id: 'approved', label: 'Approved', params: { status: 'APPROVED' } },
  { id: 'rejected', label: 'Rejected', params: { status: 'REVOKED' } },
  { id: 'expired', label: 'Expired', params: { status: 'EXPIRED' } },
  {
    id: 'expiring',
    label: 'Expiring soon',
    params: { status: 'APPROVED', expiring_within_days: EXPIRING_SOON_DAYS },
  },
];

/** Students per page of the list (the API default; at most 100). */
export const PAGE_SIZE = 25;

/** The API refuses a shorter search with `422`, so shorter text searches nothing yet. */
export const MIN_SEARCH_LENGTH = 2;
/** The search is sent once typing pauses this long (issue #88). */
export const SEARCH_DEBOUNCE_MS = 300;

/** The trimmed search text the API gets, or '' while it is too short to send. */
export function searchTerm(q: string): string {
  const query = q.trim();
  return query.length >= MIN_SEARCH_LENGTH ? query : '';
}

export function paramsFor(filter: FilterId, q: string, page = 1): UserListParams {
  const base = FILTERS.find((f) => f.id === filter)!.params;
  const query = searchTerm(q);
  return { ...base, ...(query ? { q: query } : {}), page, page_size: PAGE_SIZE };
}

/**
 * `reason` the server accepts (backend `REASON_MIN_LENGTH` / `REASON_MAX_LENGTH`): at least 5
 * characters the student can see (`visibleLength`) and at most 300 in all, after `cleanReason`.
 */
export const REASON_MIN_LENGTH = 5;
export const REASON_MAX_LENGTH = 300;

/** Each run of these becomes one space (backend `_LINE_BREAKS_AND_TABS`). */
const SPACING_CONTROLS = new Set([
  '\t',
  '\n',
  '\v',
  '\f',
  '\r',
  '\u001c',
  '\u001d',
  '\u001e',
  '\u001f',
  '\u0085',
]);
/** Embeddings, overrides and isolates: they can make text display backwards, so they go. */
const DIRECTION_CONTROL = /[\u202a-\u202e\u2066-\u2069]/u;
/** Letters and marks that draw nothing (backend `BLANK_CHARACTERS`). */
const BLANK_CHARACTERS = new Set(['\u034f', '\u115f', '\u1160', '\u2800', '\u3164', '\uffa0']);

/** Format characters (zero-width spaces and joiners, BOM, soft hyphen …) and blank letters. */
function isInvisible(ch: string): boolean {
  return /\p{Cf}/u.test(ch) || BLANK_CHARACTERS.has(ch);
}

/**
 * The reject message exactly as the API stores it (backend `clean_reason`): runs of line breaks
 * and tabs become one space, direction controls and other control characters are removed, then
 * spaces and invisible characters are trimmed from both ends. Joiners inside the text are kept,
 * because Gujarati, Hindi and emoji need them.
 */
export function cleanReason(text: string): string {
  const out: string[] = [];
  let inSpacingRun = false;
  for (const ch of text) {
    if (SPACING_CONTROLS.has(ch)) {
      if (!inSpacingRun) out.push(' ');
      inSpacingRun = true;
      continue;
    }
    inSpacingRun = false;
    if (DIRECTION_CONTROL.test(ch) || /\p{Cc}/u.test(ch)) continue;
    out.push(ch);
  }
  const trimmable = (ch: string) => /\s/u.test(ch) || isInvisible(ch);
  let start = 0;
  let end = out.length;
  while (start < end && trimmable(out[start])) start++;
  while (end > start && trimmable(out[end - 1])) end--;
  return out.slice(start, end).join('');
}

/** Characters the student can see (spaces count, invisible ones don't), counted like Python. */
export function visibleLength(text: string): number {
  let count = 0;
  for (const ch of text) if (!isInvisible(ch)) count++;
  return count;
}

/**
 * The five one-tap reasons (AM05), their `reason_code`, and exactly what the student reads for
 * each. `message` mirrors `DEFAULT_REJECTION_MESSAGES` in backend/app/services/verification.py
 * word for word (a test compares them); the preview shows it and it is sent as `reason`, so the
 * stored and emailed text is what the approver saw.
 */
export const REJECT_REASONS: ReadonlyArray<{
  code: RejectionCode;
  label: string;
  message: string | null;
}> = [
  {
    code: 'PHOTO_UNCLEAR',
    label: 'Photo is blurry or too dark',
    message: 'Your photo is blurry or too dark. Please retake it in good light.',
  },
  {
    code: 'NOT_AU_ID',
    label: 'Not an AU ID card',
    message:
      "This doesn't look like an Ahmedabad University ID card. Please send photos of the front and back of your AU ID card.",
  },
  {
    code: 'NAME_MISMATCH',
    label: "Name doesn't match",
    message:
      "The name on the ID card doesn't match your AU account. Please send photos of your own AU ID card.",
  },
  {
    code: 'PROGRAM_YEAR_MISMATCH',
    label: "Programme or year doesn't match",
    message:
      "Your programme or admission year doesn't match your ID card. Please check your details and send your photos again.",
  },
  { code: 'OTHER', label: 'Other — write a short message', message: null },
];

/** Shown when an approve/reject loses to another approver (`409`) or the student left the queue. */
export const SOMEONE_ELSE_MESSAGE = 'Someone else already checked this student.';

/** The name to show: `full_name` can be null (or blank), so fall back to the AU email. */
export function studentName(student: Pick<AdminStudent, 'full_name' | 'email'>): string {
  return student.full_name?.trim() || student.email;
}

export function firstName(fullName: string): string {
  return fullName.trim().split(/\s+/)[0] || fullName;
}

/** "BTech · 2024" */
export function programmeYear(student: Pick<AdminStudent, 'program' | 'admission_year'>) {
  return `${student.program?.name ?? 'No programme'} · ${student.admission_year ?? 'no year'}`;
}

/** "5 h", "40 min", "2 d" — compact waiting time for the queue. */
export function waitedShort(fromIso: string, nowMs: number): string {
  const minutes = Math.max(0, minutesBetween(fromIso, nowMs));
  if (minutes < 60) return `${minutes} min`;
  const hours = Math.floor(minutes / 60);
  if (hours < 48) return `${hours} h`;
  return `${Math.floor(hours / 24)} d`;
}

/** "5 hours", "40 minutes", "2 days". */
export function waitedLong(fromIso: string, nowMs: number): string {
  const minutes = Math.max(0, minutesBetween(fromIso, nowMs));
  if (minutes < 60) return `${minutes} minute${minutes === 1 ? '' : 's'}`;
  const hours = Math.floor(minutes / 60);
  if (hours < 48) return `${hours} hour${hours === 1 ? '' : 's'}`;
  return `${Math.floor(hours / 24)} days`;
}

/** "sent today 10:42 AM" / "sent Thu, 10 Dec 4:00 PM". */
export function sentLine(iso: string | null, nowMs: number | null): string {
  if (!iso) return 'photos not sent';
  const day =
    nowMs !== null && toIstDateString(iso) === toIstDateString(nowMs) ? 'today' : formatDate(iso);
  return `sent ${day} ${formatTime(iso)}`;
}

const ISO_DATE = /^\d{4}-\d{2}-\d{2}$/;

/**
 * Where the suggested end date comes from, in words: "6 months from today" (approval date +
 * `verification_validity_months`, ADR-012). Counted from the dates so it follows Booking rules,
 * and only said when `until` is exactly that many months on (with the API's end-of-month clamp);
 * otherwise — server date not loaded yet, a proposal from before IST midnight, a date that is not
 * a real one — the general "the usual renewal".
 */
export function renewalLabel(until: string, today: string | undefined): string {
  if (!today || !ISO_DATE.test(today) || !ISO_DATE.test(until)) return 'the usual renewal';
  const months =
    (Number(until.slice(0, 4)) - Number(today.slice(0, 4))) * 12 +
    (Number(until.slice(5, 7)) - Number(today.slice(5, 7)));
  if (months < 1 || addMonths(today, months) !== until) return 'the usual renewal';
  return `${months} ${months === 1 ? 'month' : 'months'} from today`;
}

/** Admission years to offer when correcting a student's details (newest first). */
export function admissionYears(thisYear: number): number[] {
  return Array.from({ length: 10 }, (_, i) => thisYear + 1 - i);
}
