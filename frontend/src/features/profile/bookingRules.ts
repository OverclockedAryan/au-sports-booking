/**
 * "How booking works" (S12) as plain sentences built from the live settings — never hard-coded
 * numbers. Sources: `me.settings` (GET /me), the daily limits from GET /me/quota/today and the
 * courts' `capacity` from GET /sports.
 */
import type { BookableSport, PublicSettings, Quota } from '@/lib/api/types';
import { formatTime, istDateTime } from '@/lib/time';

export type RuleId =
  'quota' | 'courts' | 'duration' | 'hours' | 'cancel' | 'arrive' | 'players' | 'whole-court';

export interface BookingRule {
  /** Unique key (one `players`/`whole-court` rule per sport). */
  key: string;
  id: RuleId;
  text: string;
}

const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

const clock = (hhmm: string) => formatTime(istDateTime('2026-01-01', hhmm));

function quotaRule(settings: PublicSettings, quota: Quota | undefined): BookingRule | null {
  if (!quota || quota.sports.length === 0) return null;
  const limits = [...new Set(quota.sports.map((s) => s.limit))];
  let text: string;
  if (limits.length === 1) {
    const each = plural(limits[0], 'booking');
    if (settings.quota_scope === 'per_court') text = `Up to ${each} a day on each court`;
    else if (quota.sports.length > 1) text = `Up to ${each} a day for each sport`;
    else text = `Up to ${each} a day`;
  } else {
    const per = quota.sports.map((s) => `${s.sport_name} ${s.limit}`).join(', ');
    text =
      settings.quota_scope === 'per_court'
        ? `Bookings a day on each court: ${per}`
        : `Bookings a day: ${per}`;
  }
  return { key: 'quota', id: 'quota', text };
}

function durationRule(settings: PublicSettings, sports: BookableSport[] | undefined): BookingRule {
  const base = settings.slot_duration_mins;
  const different = (sports ?? []).filter(
    (s) => s.slot_duration_override !== null && s.slot_duration_override !== base,
  );
  const extra = different.length
    ? ` (${different.map((s) => `${s.name}: ${s.slot_duration_override} minutes`).join(', ')})`
    : '';
  return { key: 'duration', id: 'duration', text: `Each booking is ${base} minutes${extra}` };
}

function hoursRule(settings: PublicSettings): BookingRule {
  const days = settings.advance_booking_days;
  const window = days === 0 ? 'book for today only' : `book up to ${plural(days, 'day')} ahead`;
  return {
    key: 'hours',
    id: 'hours',
    text: `Open ${clock(settings.opening_time)} – ${clock(settings.closing_time)}, ${window}`,
  };
}

function cancelRule(settings: PublicSettings): BookingRule {
  let text: string;
  if (!settings.enable_self_cancellation) text = 'To cancel a booking, ask the sports office';
  else if (settings.self_cancel_cutoff_mins === 0) text = 'Cancel free any time before the start';
  else text = `Cancel free up to ${settings.self_cancel_cutoff_mins} min before`;
  return { key: 'cancel', id: 'cancel', text };
}

function arriveRule(settings: PublicSettings): BookingRule {
  const mins = settings.no_show_after_mins;
  return {
    key: 'arrive',
    id: 'arrive',
    text: mins === 0 ? 'Arrive by the start time' : `Arrive within ${mins} min of the start`,
  };
}

function capacityRules(sports: BookableSport[] | undefined): BookingRule[] {
  return (sports ?? [])
    .filter((sport) => sport.venues.length > 0)
    .map((sport): BookingRule => {
      const capacities = sport.venues.map((v) => v.capacity);
      const max = Math.max(...capacities);
      if (max <= 1) {
        return {
          key: `capacity-${sport.id}`,
          id: 'whole-court',
          text: `${sport.name}: you book the whole court`,
        };
      }
      const upTo = capacities.every((c) => c === max) ? '' : 'up to ';
      return {
        key: `capacity-${sport.id}`,
        id: 'players',
        text: `${sport.name} courts fit ${upTo}${max} players`,
      };
    });
}

export function bookingRules({
  settings,
  quota,
  sports,
}: {
  settings: PublicSettings;
  quota?: Quota;
  sports?: BookableSport[];
}): BookingRule[] {
  const rules: Array<BookingRule | null> = [
    quotaRule(settings, quota),
    settings.max_courts_per_day !== null
      ? {
          key: 'courts',
          id: 'courts',
          text: `Up to ${plural(settings.max_courts_per_day, 'different court')} a day`,
        }
      : null,
    durationRule(settings, sports),
    cancelRule(settings),
    arriveRule(settings),
    ...capacityRules(sports),
    hoursRule(settings),
  ];
  return rules.filter((rule): rule is BookingRule => rule !== null);
}
