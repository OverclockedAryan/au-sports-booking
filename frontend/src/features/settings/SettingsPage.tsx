import { useMutation, useQueryClient } from '@tanstack/react-query';
import { Ban, CalendarCheck, CircleCheck, IdCard, Undo2, type LucideIcon } from 'lucide-react';
import { useState, type ReactNode } from 'react';
import { Banner, Button, Card, PageHeader, Skeleton, useToast } from '@/components/ui';
import { isApiError } from '@/lib/api/client';
import { updateAdminSettings } from '@/lib/api/endpoints';
import { getErrorMessage } from '@/lib/api/errors';
import { useSettings } from '@/lib/api/queries';
import { queryKeys } from '@/lib/api/queryKeys';
import type { Settings, SettingsPatch } from '@/lib/api/types';
import { formatLongDate, hhmmToMinutes } from '@/lib/time';
import { PillSelect, PillTime, RuleSentence, type PillOption } from './RuleParts';
import { StickySaveBar } from './StickySaveBar';

type Key = keyof SettingsPatch;

/** Keys that belong to one sentence count as one changed rule. */
const RULE_OF: Partial<Record<Key, string>> = {
  closing_time: 'opening_time',
  academic_year_end_day: 'academic_year_end_month',
};

const MONTHS = [
  'January',
  'February',
  'March',
  'April',
  'May',
  'June',
  'July',
  'August',
  'September',
  'October',
  'November',
  'December',
];

const plural = (n: number, one: string, many = `${one}s`) => `${n} ${n === 1 ? one : many}`;

/** Options for a number setting; keeps an unusual current value selectable. */
function numberOptions(
  values: readonly number[],
  current: number | null,
  label: (n: number) => string,
  notSetLabel?: string,
): PillOption[] {
  const list = [...values];
  if (current !== null && !list.includes(current)) list.push(current);
  list.sort((a, b) => a - b);
  return [
    ...(notSetLabel !== undefined ? [{ value: '', label: notSetLabel }] : []),
    ...list.map((n) => ({ value: String(n), label: label(n) })),
  ];
}

const toNumber = (value: string) => (value === '' ? null : Number(value));

/** "8:00" (12-hour, no AM/PM) for slot examples. */
function clock(minutes: number) {
  const h = Math.floor(minutes / 60) % 12 || 12;
  return `${h}:${String(minutes % 60).padStart(2, '0')}`;
}

function Section({
  icon: Icon,
  title,
  children,
}: {
  icon: LucideIcon;
  title: string;
  children: ReactNode;
}) {
  const id = `rules-${title.toLowerCase().replace(/\W+/g, '-')}`;
  return (
    <Card as="section" padding="lg" aria-labelledby={id}>
      <h2 id={id} className="mb-2 flex items-center gap-2.5 text-lg font-bold text-ink">
        <Icon aria-hidden="true" size={22} strokeWidth={2} className="text-au-red" />
        {title}
      </h2>
      {children}
    </Card>
  );
}

/**
 * AD08 — Booking rules (Super admin). Every rule is a sentence with its value in a pill; unset
 * values show an amber "Not set yet"; the sticky save bar appears only when something changed.
 */
/** Under the opening-hours sentence (schedule changes are recorded with when they take effect). */
export const HOURS_HELP =
  'New hours count from the moment you save. Usage numbers on History keep the hours that applied on each day.';

export default function SettingsPage() {
  const settings = useSettings();
  const toast = useToast();
  const queryClient = useQueryClient();
  const [edits, setEdits] = useState<SettingsPatch>({});
  const [warnings, setWarnings] = useState<string[]>([]);

  const save = useMutation({
    mutationFn: (patch: SettingsPatch) => updateAdminSettings(patch),
    onSuccess: async (result) => {
      queryClient.setQueryData<Settings>(queryKeys.admin.settings, result.settings);
      setEdits({});
      setWarnings(result.warnings);
      toast.show({
        tone: 'success',
        icon: CircleCheck,
        message: 'Booking rules saved. They apply straight away.',
      });
      await Promise.all([
        queryClient.invalidateQueries({ queryKey: queryKeys.me }),
        queryClient.invalidateQueries({ queryKey: queryKeys.slots.all }),
        queryClient.invalidateQueries({ queryKey: queryKeys.admin.home }),
        queryClient.invalidateQueries({ queryKey: queryKeys.admin.auditAll }),
      ]);
    },
  });

  if (settings.isPending) {
    return (
      <div>
        <PageHeader title="Booking rules" />
        <div className="flex flex-col gap-4" aria-busy="true">
          <Skeleton className="h-64 rounded-xl" />
          <Skeleton className="h-40 rounded-xl" />
        </div>
      </div>
    );
  }
  if (settings.error || !settings.data) {
    return (
      <div>
        <PageHeader title="Booking rules" />
        <Banner
          tone="danger"
          title="We couldn't load the booking rules"
          text={getErrorMessage(settings.error)}
          action={
            <Button size="sm" variant="secondary" onClick={() => void settings.refetch()}>
              Try again
            </Button>
          }
        />
      </div>
    );
  }

  const server = settings.data;
  const value: Settings = { ...server, ...edits };
  const changedKeys = (Object.keys(edits) as Key[]).filter(
    (key) => JSON.stringify(edits[key]) !== JSON.stringify(server[key]),
  );
  const changedRules = new Set(changedKeys.map((key) => RULE_OF[key] ?? key)).size;
  const isChanged = (...keys: Key[]) => keys.some((k) => changedKeys.includes(k));

  function set<K extends Key>(key: K, next: Settings[K]) {
    save.reset();
    setEdits((current) => ({ ...current, [key]: next }));
  }

  const hoursError =
    value.opening_time && value.closing_time && value.opening_time >= value.closing_time
      ? 'Opening time must be before closing time.'
      : undefined;

  function onSave() {
    if (hoursError) return;
    const patch = Object.fromEntries(changedKeys.map((k) => [k, value[k]])) as SettingsPatch;
    save.mutate(patch);
  }

  const open = hhmmToMinutes(value.opening_time);
  const close = hhmmToMinutes(value.closing_time);
  const slot = value.slot_duration_mins;
  const slotExample =
    close - open >= slot * 2
      ? `Courts will show times like ${clock(open)}–${clock(open + slot)}, ${clock(open + slot)}–${clock(open + 2 * slot)} … ` +
        ((close - open) % slot >= value.walk_in_cutoff_mins && (close - open) % slot > 0
          ? 'A shorter last slot is added because time is left over.'
          : 'A shorter last slot is added if time is left over.')
      : undefined;
  const lateExample = `Example: a ${clock(14 * 60)}–${clock(14 * 60 + slot)} PM game can still be booked until ${clock(14 * 60 + slot - value.walk_in_cutoff_mins)} PM.`;
  const minutes = (n: number) => (n === 0 ? 'right' : plural(n, 'minute'));
  const approverValue = value.id_approver_roles.includes('reception_admin') ? 'both' : 'super';
  const monthDays = value.academic_year_end_month
    ? new Date(Date.UTC(2025, value.academic_year_end_month, 0)).getUTCDate()
    : 31;

  return (
    <div>
      <PageHeader
        title="Booking rules"
        subtitle="Read each rule as a sentence. Click a highlighted value to change it."
      />
      {server.updated_at && (
        <p className="-mt-3 mb-5 text-[0.9375rem] text-slate">
          Last changed {server.updated_by_name ? `by ${server.updated_by_name} ` : ''}on{' '}
          {formatLongDate(server.updated_at)}.
        </p>
      )}

      {warnings.length > 0 && (
        <Banner
          tone="warn"
          className="mb-5"
          title="Saved — please note"
          text={warnings.join(' ')}
          onDismiss={() => setWarnings([])}
        />
      )}
      {save.error ? (
        <Banner
          tone="danger"
          className="mb-5"
          title="Not saved"
          text={
            isApiError(save.error, 'INVALID_SETTINGS') && save.error.message
              ? save.error.message
              : getErrorMessage(save.error)
          }
        />
      ) : null}

      <div className="flex flex-col gap-5">
        <Section icon={CalendarCheck} title="Booking">
          {/* api-design.md: each schedule change is audit-logged with before/after hours and
              `effective_at`, so historical usage numbers use the hours in force at the time. */}
          <RuleSentence error={hoursError} help={HOURS_HELP}>
            <span>Courts are open from</span>
            <PillTime
              label="Courts are open from"
              value={value.opening_time}
              onChange={(v) => set('opening_time', v)}
              invalid={Boolean(hoursError)}
              changed={isChanged('opening_time')}
            />
            <span>to</span>
            <PillTime
              label="Courts close at"
              value={value.closing_time}
              onChange={(v) => set('closing_time', v)}
              invalid={Boolean(hoursError)}
              changed={isChanged('closing_time')}
            />
          </RuleSentence>

          <RuleSentence help={slotExample}>
            <span>Each booking lasts</span>
            <PillSelect
              label="Each booking lasts"
              value={String(value.slot_duration_mins)}
              options={numberOptions(
                [30, 45, 60, 90, 120],
                value.slot_duration_mins,
                (n) => `${n} minutes`,
              )}
              onChange={(v) => set('slot_duration_mins', Number(v))}
              changed={isChanged('slot_duration_mins')}
            />
          </RuleSentence>

          <RuleSentence>
            <span>Students can book</span>
            <PillSelect
              label="How far ahead students can book"
              value={String(value.advance_booking_days)}
              options={numberOptions([0, 1, 2, 3, 7], value.advance_booking_days, (n) =>
                n === 0 ? 'on the same day only' : `up to ${plural(n, 'day')} ahead`,
              )}
              onChange={(v) => set('advance_booking_days', Number(v))}
              changed={isChanged('advance_booking_days')}
            />
          </RuleSentence>

          <RuleSentence help="A sport can have its own limit — set it on Courts & spots.">
            <span>Each student can book up to</span>
            <PillSelect
              label="Bookings per student per day"
              value={String(value.default_daily_quota)}
              options={numberOptions([1, 2, 3, 4, 5, 6], value.default_daily_quota, (n) =>
                plural(n, 'time'),
              )}
              onChange={(v) => set('default_daily_quota', Number(v))}
              changed={isChanged('default_daily_quota')}
            />
            <span>a day</span>
            <PillSelect
              label="The daily limit counts"
              value={value.quota_scope}
              options={[
                { value: 'per_sport', label: 'for each sport' },
                { value: 'per_court', label: 'on each court' },
              ]}
              onChange={(v) => set('quota_scope', v as Settings['quota_scope'])}
              changed={isChanged('quota_scope')}
            />
          </RuleSentence>

          <RuleSentence help="Counts different courts or tables in a day, across all sports.">
            <span>Each student can play on</span>
            <PillSelect
              label="Different courts per student per day"
              value={value.max_courts_per_day === null ? '' : String(value.max_courts_per_day)}
              options={numberOptions(
                [1, 2, 3, 4],
                value.max_courts_per_day,
                (n) => `up to ${n}`,
                'any number of',
              )}
              onChange={(v) => set('max_courts_per_day', toNumber(v))}
              changed={isChanged('max_courts_per_day')}
            />
            <span>different courts a day</span>
          </RuleSentence>

          <RuleSentence help={lateExample}>
            <span>Students can join a game that has started if at least</span>
            <PillSelect
              label="Late booking: minutes that must be left"
              value={String(value.walk_in_cutoff_mins)}
              options={numberOptions([0, 5, 10, 15, 20, 30], value.walk_in_cutoff_mins, (n) =>
                plural(n, 'minute'),
              )}
              onChange={(v) => set('walk_in_cutoff_mins', Number(v))}
              changed={isChanged('walk_in_cutoff_mins')}
            />
            <span>are left</span>
          </RuleSentence>
        </Section>

        <Section icon={Undo2} title="Cancelling and no-shows">
          <RuleSentence>
            <span>Students</span>
            <PillSelect
              label="Students can cancel their own bookings"
              value={value.enable_self_cancellation ? 'yes' : 'no'}
              options={[
                { value: 'yes', label: 'can' },
                { value: 'no', label: "can't" },
              ]}
              onChange={(v) => set('enable_self_cancellation', v === 'yes')}
              changed={isChanged('enable_self_cancellation')}
            />
            <span>cancel their own bookings</span>
          </RuleSentence>

          {value.enable_self_cancellation && (
            <RuleSentence help="They can always undo a new booking within 3 minutes of making it.">
              <span>Students can cancel for free until</span>
              <PillSelect
                label="Free cancelling ends this long before the start"
                value={String(value.self_cancel_cutoff_mins)}
                options={numberOptions(
                  [0, 15, 30, 45, 60, 120, 180],
                  value.self_cancel_cutoff_mins,
                  (n) =>
                    n === 0
                      ? 'the moment'
                      : n >= 60 && n % 60 === 0
                        ? plural(n / 60, 'hour')
                        : `${n} minutes`,
                )}
                onChange={(v) => set('self_cancel_cutoff_mins', Number(v))}
                changed={isChanged('self_cancel_cutoff_mins')}
              />
              <span>before the start</span>
            </RuleSentence>
          )}

          <RuleSentence help="The spot then opens up for someone else.">
            <span>Staff can mark a player as no-show</span>
            <PillSelect
              label="No-show can be marked this long after the start"
              value={String(value.no_show_after_mins)}
              options={numberOptions([0, 5, 10, 15, 20, 30], value.no_show_after_mins, minutes)}
              onChange={(v) => set('no_show_after_mins', Number(v))}
              changed={isChanged('no_show_after_mins')}
            />
            <span>after the start</span>
          </RuleSentence>
        </Section>

        <Section icon={IdCard} title="ID approval">
          <RuleSentence help="Super admins can always approve IDs. View only staff never can.">
            <span>New students are approved by</span>
            <PillSelect
              label="Who approves new students"
              value={approverValue}
              options={[
                { value: 'both', label: 'Reception or Super admin' },
                { value: 'super', label: 'Super admin only' },
              ]}
              onChange={(v) =>
                set(
                  'id_approver_roles',
                  v === 'both' ? ['super_admin', 'reception_admin'] : ['super_admin'],
                )
              }
              changed={isChanged('id_approver_roles')}
            />
          </RuleSentence>

          <RuleSentence help="Until this is set, staff choose an end date each time they approve. Options: a number of months, or until the end of the student's programme (below). If both are set, the earlier date wins.">
            <span>Approved access lasts</span>
            <PillSelect
              label="Approved access lasts"
              value={
                value.verification_validity_months === null
                  ? ''
                  : String(value.verification_validity_months)
              }
              options={numberOptions(
                [3, 6, 9, 12, 18, 24],
                value.verification_validity_months,
                (n) => plural(n, 'month'),
                'Not set yet',
              )}
              onChange={(v) => set('verification_validity_months', toNumber(v))}
              notSet={value.verification_validity_months === null}
              changed={isChanged('verification_validity_months')}
            />
          </RuleSentence>

          <RuleSentence help="Access then ends on this date in the year the student's programme finishes (admission year + programme length).">
            <span>Or until the end of their programme — the academic year ends on</span>
            {value.academic_year_end_month !== null && (
              <PillSelect
                label="Academic year ends: day"
                value={String(value.academic_year_end_day ?? monthDays)}
                options={Array.from({ length: monthDays }, (_, i) => ({
                  value: String(i + 1),
                  label: String(i + 1),
                }))}
                onChange={(v) => set('academic_year_end_day', Number(v))}
                changed={isChanged('academic_year_end_day')}
              />
            )}
            <PillSelect
              label="Academic year ends: month"
              value={
                value.academic_year_end_month === null ? '' : String(value.academic_year_end_month)
              }
              options={[
                { value: '', label: 'Not set yet' },
                ...MONTHS.map((m, i) => ({ value: String(i + 1), label: m })),
              ]}
              onChange={(v) => {
                const month = toNumber(v);
                set('academic_year_end_month', month);
                if (month === null) set('academic_year_end_day', null);
                else {
                  const days = new Date(Date.UTC(2025, month, 0)).getUTCDate();
                  const day = value.academic_year_end_day;
                  set('academic_year_end_day', day === null || day > days ? days : day);
                }
              }}
              notSet={value.academic_year_end_month === null}
              changed={isChanged('academic_year_end_month')}
            />
          </RuleSentence>

          <RuleSentence>
            <span>Remind students</span>
            <PillSelect
              label="Reminder before access ends"
              value={String(value.expiry_reminder_days)}
              options={numberOptions([7, 14, 21, 30, 45, 60], value.expiry_reminder_days, (n) =>
                plural(n, 'day'),
              )}
              onChange={(v) => set('expiry_reminder_days', Number(v))}
              changed={isChanged('expiry_reminder_days')}
            />
            <span>before their access ends</span>
          </RuleSentence>
        </Section>

        <Section icon={Ban} title="Blocking courts">
          <RuleSentence help={`For example ${clock(16 * 60)}–${clock(16 * 60 + 90)} PM.`}>
            <span>Blocks start and end on</span>
            <PillSelect
              label="Block times step"
              value={String(value.block_granularity_mins)}
              options={numberOptions([5, 10, 15, 30, 60], value.block_granularity_mins, (n) =>
                n === 60 ? 'the hour' : `${n}-minute steps`,
              )}
              onChange={(v) => set('block_granularity_mins', Number(v))}
              changed={isChanged('block_granularity_mins')}
            />
          </RuleSentence>
          <RuleSentence help="Stops a typo from closing a court for years.">
            <span>A repeating block can last up to</span>
            <PillSelect
              label="Longest repeating block"
              value={String(value.max_block_series_days)}
              options={numberOptions(
                [28, 56, 91, 122, 183, 274, 366],
                value.max_block_series_days,
                (n) =>
                  n === 366
                    ? 'a year'
                    : n >= 90
                      ? `${Math.round(n / 30.4)} months`
                      : plural(Math.round(n / 7), 'week'),
              )}
              onChange={(v) => set('max_block_series_days', Number(v))}
              changed={isChanged('max_block_series_days')}
            />
          </RuleSentence>
        </Section>
      </div>

      <StickySaveBar
        count={changedRules}
        noun="rule"
        saving={save.isPending}
        onDiscard={() => {
          save.reset();
          setEdits({});
        }}
        onSave={onSave}
      />
    </div>
  );
}
