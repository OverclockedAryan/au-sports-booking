import type { AdminStudent, ProposedUntilSource, UserListParams } from '@/lib/api/types';
import { formatDate, formatTime, minutesBetween, toIstDateString } from '@/lib/time';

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

/** The name to show: `full_name` can be null, so fall back to the AU email. */
export function studentName(student: Pick<AdminStudent, 'full_name' | 'email'>): string {
  return student.full_name ?? student.email;
}

/** The five one-tap reasons (AM05) and exactly what the student reads for each. */
export const REJECT_REASONS = [
  {
    id: 'blurry',
    label: 'Photo is blurry or too dark',
    message:
      'Your photo is blurry or too dark. Please retake it in good light with all 4 corners showing.',
  },
  {
    id: 'not_au',
    label: 'Not an AU ID card',
    message:
      "This isn't an Ahmedabad University ID card. Please send photos of the front and back of your AU ID card.",
  },
  {
    id: 'name',
    label: "Name doesn't match",
    message:
      "The name on the card doesn't match the name on your account. Please send photos of your own AU ID card.",
  },
  {
    id: 'programme',
    label: "Programme or year doesn't match",
    message:
      "The programme or admission year you picked doesn't match your ID card. Please check your details and send the photos again.",
  },
  { id: 'other', label: 'Other — write a short message', message: null },
] as const;

export type RejectReasonId = (typeof REJECT_REASONS)[number]['id'];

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

export function sourceLabel(source: ProposedUntilSource | null) {
  if (source === 'validity_months') return 'from the re-check period';
  if (source === 'programme_end') return 'from programme length';
  return 'from the booking rules';
}

/** Admission years to offer when correcting a student's details (newest first). */
export function admissionYears(thisYear: number): number[] {
  return Array.from({ length: 10 }, (_, i) => thisYear + 1 - i);
}
