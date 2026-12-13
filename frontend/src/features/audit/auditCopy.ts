import { ROLE_META } from '@/auth/roles';
import { isStaffRole } from '@/lib/api/types';

/**
 * Plain words for activity-log rows.
 * TODO(contract): `action_type` values are not enumerated in the docs; these are the ones the
 * mock backend writes. Unknown types fall back to a tidied-up version of the code.
 */
export const ACTION_LABELS: Record<string, string> = {
  ID_APPROVED: 'ID approved',
  ID_REJECTED: 'ID rejected',
  ID_PHOTOS_DELETED: 'ID photos deleted',
  VERIFICATION_UPDATED: 'Student details corrected',
  BOOKING_NO_SHOW: 'Marked a no-show',
  BOOKING_NO_SHOW_UNDONE: 'No-show undone',
  BOOKING_CANCELLED_BY_STAFF: 'Booking cancelled by staff',
  BLOCK_CREATED: 'Block added',
  BLOCK_UPDATED: 'Block changed',
  BLOCK_REMOVED: 'Block removed',
  VENUE_CREATED: 'Court added',
  VENUE_UPDATED: 'Court changed',
  SPORT_CREATED: 'Sport added',
  SPORT_UPDATED: 'Sport changed',
  PROGRAM_CREATED: 'Programme added',
  PROGRAM_UPDATED: 'Programme changed',
  SETTINGS_UPDATED: 'Booking rules changed',
  STAFF_ADDED: 'Staff member added',
  STAFF_ROLE_CHANGED: 'Role changed',
  STAFF_REMOVED: 'Staff member removed',
};

export function actionLabel(action: string): string {
  if (ACTION_LABELS[action]) return ACTION_LABELS[action];
  const words = action.toLowerCase().replace(/_/g, ' ');
  return words.charAt(0).toUpperCase() + words.slice(1);
}

const FIELD_LABELS: Record<string, string> = {
  name: 'Name',
  capacity: 'Players per time slot',
  is_active: 'Open',
  maintenance_note: 'Staff note',
  role: 'Role',
  start_time: 'Starts',
  end_time: 'Ends',
  verification_status: 'ID status',
  verified_until: 'Can book until',
  daily_quota_override: 'Daily limit for this sport',
  slot_duration_override: 'Booking length for this sport',
  opening_time: 'Courts open from',
  closing_time: 'Courts close at',
  slot_duration_mins: 'Each booking lasts',
  block_granularity_mins: 'Block time steps',
  max_block_series_days: 'Longest repeating block',
  quota_scope: 'Daily limit counts',
  default_daily_quota: 'Bookings per student per day',
  max_courts_per_day: 'Different courts per day',
  walk_in_cutoff_mins: 'Late booking cutoff',
  enable_self_cancellation: 'Students can cancel',
  self_cancel_cutoff_mins: 'Free cancel until',
  advance_booking_days: 'Days ahead students can book',
  no_show_after_mins: 'No-show can be marked after',
  id_approver_roles: 'Who approves new students',
  verification_validity_months: 'Approved access lasts',
  expiry_reminder_days: 'Reminder before access ends',
  weekdays: 'Days',
};

export function fieldLabel(key: string): string {
  if (FIELD_LABELS[key]) return FIELD_LABELS[key];
  const words = key.replace(/_/g, ' ');
  return words.charAt(0).toUpperCase() + words.slice(1);
}

const WEEKDAYS = ['Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat', 'Sun'];

/** A before/after value in words ("4 spots", "Closed", "Reception admin", "Not set"). */
export function valueWords(key: string, value: unknown): string {
  if (value === null || value === undefined || value === '') return 'Not set';
  if (key === 'is_active') return value ? 'Open' : 'Closed';
  if (key === 'capacity' && typeof value === 'number') {
    return value === 1 ? 'Whole court' : `${value} spots`;
  }
  if (key === 'quota_scope') return value === 'per_court' ? 'per court' : 'per sport';
  if (key === 'verification_status' && typeof value === 'string') {
    const words: Record<string, string> = {
      APPROVED: 'Approved',
      PENDING: 'Waiting for a check',
      REVOKED: 'Rejected',
      EXPIRED: 'Expired',
    };
    return words[value] ?? value;
  }
  if (key === 'weekdays' && Array.isArray(value)) {
    return value.map((d) => WEEKDAYS[Number(d)] ?? String(d)).join(', ');
  }
  if (typeof value === 'boolean') return value ? 'On' : 'Off';
  if (typeof value === 'number') {
    if (key.endsWith('_mins')) return `${value} min`;
    if (key.endsWith('_days')) return `${value} ${value === 1 ? 'day' : 'days'}`;
    if (key.endsWith('_months')) return `${value} ${value === 1 ? 'month' : 'months'}`;
    return String(value);
  }
  if (typeof value === 'string' && isStaffRole(value as never)) {
    return ROLE_META[value as keyof typeof ROLE_META].label;
  }
  if (Array.isArray(value)) {
    return value
      .map((v) =>
        typeof v === 'string' && isStaffRole(v as never)
          ? ROLE_META[v as keyof typeof ROLE_META].label
          : String(v),
      )
      .join(' and ');
  }
  if (typeof value === 'string') return value;
  return JSON.stringify(value);
}

/** "Players per time slot: 2 spots → 4 spots" lines from `details.before` / `details.after`. */
export function changeLines(details: {
  before?: Record<string, unknown>;
  after?: Record<string, unknown>;
}): string[] {
  const before = details.before ?? {};
  const after = details.after ?? {};
  const keys = [...new Set([...Object.keys(before), ...Object.keys(after)])];
  return keys.map((key) => {
    const label = fieldLabel(key);
    if (!(key in before)) return `${label}: ${valueWords(key, after[key])}`;
    if (!(key in after)) return `${label} was ${valueWords(key, before[key])}`;
    return `${label}: ${valueWords(key, before[key])} → ${valueWords(key, after[key])}`;
  });
}
