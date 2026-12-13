import {
  Ban,
  CalendarCheck,
  CircleCheck,
  Download,
  History as HistoryIcon,
  Search,
  UserX,
  X,
  type LucideIcon,
} from 'lucide-react';
import { useState } from 'react';
import {
  Banner,
  Button,
  Card,
  Chip,
  EmptyState,
  Input,
  PageHeader,
  Select,
  Skeleton,
  Tag,
  useToast,
  type TagTone,
} from '@/components/ui';
import { shortName } from '@/features/blocks/blockModel';
import { useDebouncedValue } from '@/features/blocks/hooks';
import { getErrorMessage } from '@/lib/api/errors';
import { useSports, useStaffHomeSummary } from '@/lib/api/queries';
import type { BookingStatus, HistoryParams, HistoryRow } from '@/lib/api/types';
import { officeReasonForStaff } from '@/lib/cancellationReason';
import { addDays } from '@/lib/time';
import { monthStart, serverToday, weekStart, whenLabel } from './dates';
import { MonthNumbers } from './MonthNumbers';
import { downloadHistoryCsv, useHistory } from './queries';

type StatusFilter = 'all' | 'played' | 'no_show' | 'cancelled';
type RangePreset = 'today' | 'week' | 'last7' | 'month' | 'last30' | 'custom';

const STATUS_CHIPS: ReadonlyArray<{ value: StatusFilter; label: string }> = [
  { value: 'all', label: 'All' },
  { value: 'played', label: 'Played' },
  { value: 'no_show', label: 'No-show' },
  { value: 'cancelled', label: 'Cancelled' },
];

const STATUS_PARAM: Record<StatusFilter, HistoryParams['status']> = {
  all: undefined,
  played: 'CONFIRMED',
  no_show: 'NO_SHOW',
  cancelled: ['CANCELLED_BY_USER', 'CANCELLED_BY_ADMIN'],
};

const RANGE_LABEL: Record<RangePreset, string> = {
  today: 'today',
  week: 'this week',
  last7: 'in the last 7 days',
  month: 'this month',
  last30: 'in the last 30 days',
  custom: 'in these dates',
};

function rangeDates(preset: RangePreset, today: string, custom: { from: string; to: string }) {
  switch (preset) {
    case 'today':
      return { from: today, to: today };
    case 'week':
      return { from: weekStart(today), to: today };
    case 'last7':
      return { from: addDays(today, -6), to: today };
    case 'month':
      return { from: monthStart(today), to: today };
    case 'last30':
      return { from: addDays(today, -29), to: today };
    case 'custom':
      return { from: custom.from, to: custom.to };
  }
}

function firstNameInitial(name: string | null) {
  return name?.trim() ? shortName(name) : null;
}

/** "What happened" tag + extra words (who marked a no-show, why it was cancelled). */
function outcome(
  row: HistoryRow,
  nowMs: number | undefined,
): { label: string; tone: TagTone; icon: LucideIcon; extra: string | null } {
  const status: BookingStatus = row.status;
  if (status === 'CONFIRMED') {
    const over = Date.parse(row.end_time) <= (nowMs ?? Number.POSITIVE_INFINITY);
    return over
      ? { label: 'Played', tone: 'green', icon: CircleCheck, extra: null }
      : { label: 'Booked', tone: 'blue', icon: CalendarCheck, extra: null };
  }
  if (status === 'NO_SHOW') {
    const by = firstNameInitial(row.no_show_by_name);
    return { label: 'No-show', tone: 'danger', icon: UserX, extra: by ? `by ${by}` : null };
  }
  if (status === 'CANCELLED_BY_USER') {
    return {
      label: 'Cancelled by student',
      tone: 'neutral',
      icon: X,
      extra: row.cancellation_reason,
    };
  }
  return {
    label: 'Cancelled by office',
    tone: 'gold',
    icon: Ban,
    extra: officeReasonForStaff(row.cancellation_reason),
  };
}

/**
 * AD09 — History & export (all staff; View only can view and download). Search, dates, sport and
 * status filters; a table on desktop and cards on phones; "Download spreadsheet" (CSV with the
 * same filters); "Show more" paging; this month's numbers below.
 */
export default function HistoryPage() {
  const toast = useToast();
  const { data: summary } = useStaffHomeSummary();
  const serverNow = summary?.server_time ? Date.parse(summary.server_time) : undefined;
  const today = serverToday(summary?.server_time);
  const { data: sports = [] } = useSports();

  const [search, setSearch] = useState('');
  const [preset, setPreset] = useState<RangePreset>('week');
  const [custom, setCustom] = useState({ from: addDays(today, -6), to: today });
  const [sportId, setSportId] = useState('');
  const [status, setStatus] = useState<StatusFilter>('all');
  const [student, setStudent] = useState<{ id: string; name: string } | null>(null);
  const [downloading, setDownloading] = useState(false);

  const q = useDebouncedValue(search.trim(), 300);
  const range = rangeDates(preset, today, custom);
  const rangeError =
    preset === 'custom' && range.from > range.to
      ? 'The first date is after the last date.'
      : undefined;
  const params: HistoryParams = {
    q: q || undefined,
    from_date: range.from || undefined,
    to_date: range.to || undefined,
    sport_id: sportId ? Number(sportId) : undefined,
    status: STATUS_PARAM[status],
    user_id: student?.id,
  };
  const history = useHistory(params);
  const pages = history.data?.pages ?? [];
  const rows = pages.flatMap((p) => p.items);
  const total = pages[0]?.total ?? 0;
  const userSummary = pages[0]?.user_summary;

  async function download() {
    setDownloading(true);
    try {
      await downloadHistoryCsv(params);
      toast.show({ tone: 'success', icon: Download, message: 'Spreadsheet downloaded.' });
    } catch (error) {
      toast.show({ tone: 'danger', message: getErrorMessage(error) });
    } finally {
      setDownloading(false);
    }
  }

  const monthName = new Intl.DateTimeFormat('en-GB', { month: 'long', timeZone: 'UTC' }).format(
    new Date(`${today}T00:00:00Z`),
  );

  return (
    <div>
      <PageHeader
        title="History & export"
        subtitle="Every booking, no-show and cancellation. Download for reports."
        actions={
          <Button
            variant="secondary"
            leadingIcon={Download}
            loading={downloading}
            onClick={() => void download()}
          >
            Download spreadsheet
          </Button>
        }
      />

      <div className="mb-4 flex flex-col gap-3 lg:flex-row lg:flex-wrap lg:items-end">
        <div className="relative lg:w-80">
          <Search
            aria-hidden="true"
            size={20}
            strokeWidth={2}
            className="pointer-events-none absolute bottom-3.5 left-3.5 text-slate"
          />
          <Input
            label="Search"
            hideLabel
            type="search"
            placeholder="Student name or email"
            value={search}
            onChange={(e) => setSearch(e.target.value)}
            className="pl-11"
          />
        </div>
        <div className="grid grid-cols-2 gap-3 sm:flex sm:flex-wrap">
          <Select
            label="Dates"
            hideLabel
            value={preset}
            onChange={(e) => setPreset(e.target.value as RangePreset)}
            options={[
              { value: 'today', label: 'Today' },
              { value: 'week', label: 'This week' },
              { value: 'last7', label: 'Last 7 days' },
              { value: 'month', label: 'This month' },
              { value: 'last30', label: 'Last 30 days' },
              { value: 'custom', label: 'Pick dates…' },
            ]}
            className="font-semibold sm:w-44"
          />
          <Select
            label="Sport"
            hideLabel
            value={sportId}
            onChange={(e) => setSportId(e.target.value)}
            options={[
              { value: '', label: 'All sports' },
              ...sports.map((s) => ({ value: String(s.id), label: s.name })),
            ]}
            className="font-semibold sm:w-44"
          />
        </div>
        <div
          role="group"
          aria-label="What happened"
          className="flex gap-2 overflow-x-auto pb-1 lg:ml-auto lg:pb-0"
        >
          {STATUS_CHIPS.map((chip) => (
            <Chip
              key={chip.value}
              selected={status === chip.value}
              onClick={() => setStatus(chip.value)}
            >
              {chip.label}
            </Chip>
          ))}
        </div>
      </div>

      {preset === 'custom' && (
        <div className="mb-4 flex flex-wrap gap-3">
          <Input
            label="From"
            type="date"
            value={custom.from}
            max={today}
            onChange={(e) => setCustom((c) => ({ ...c, from: e.target.value }))}
            wrapperClassName="w-44"
            error={rangeError}
          />
          <Input
            label="To"
            type="date"
            value={custom.to}
            max={today}
            onChange={(e) => setCustom((c) => ({ ...c, to: e.target.value }))}
            wrapperClassName="w-44"
          />
        </div>
      )}

      {student && (
        <Card className="mb-4 flex flex-wrap items-center gap-x-4 gap-y-2" padding="sm">
          <p className="font-semibold text-ink">{student.name}</p>
          {userSummary && (
            <p className="text-[0.9375rem] text-charcoal">
              {userSummary.bookings} {userSummary.bookings === 1 ? 'booking' : 'bookings'} ·{' '}
              {userSummary.cancellations} cancelled · {userSummary.no_shows}{' '}
              {userSummary.no_shows === 1 ? 'no-show' : 'no-shows'} {RANGE_LABEL[preset]}
            </p>
          )}
          <Button
            variant="ghost"
            size="sm"
            leadingIcon={X}
            onClick={() => setStudent(null)}
            className="ml-auto"
          >
            Show everyone
          </Button>
        </Card>
      )}

      {history.isPending ? (
        <div className="flex flex-col gap-2" aria-busy="true">
          <Skeleton className="h-14 rounded-xl" />
          <Skeleton className="h-14 rounded-xl" />
          <Skeleton className="h-14 rounded-xl" />
        </div>
      ) : history.error ? (
        <Banner
          tone="danger"
          title="We couldn't load the history"
          text={getErrorMessage(history.error)}
          action={
            <Button size="sm" variant="secondary" onClick={() => void history.refetch()}>
              Try again
            </Button>
          }
        />
      ) : rows.length === 0 ? (
        <EmptyState
          icon={HistoryIcon}
          title="Nothing found"
          text="No bookings match these filters. Try other dates or clear the search."
        />
      ) : (
        <>
          <table className="w-full border-separate border-spacing-0 text-left max-md:block">
            <caption className="sr-only">Bookings {RANGE_LABEL[preset]}</caption>
            <thead className="max-md:sr-only">
              <tr className="text-sm font-semibold text-charcoal">
                {['When', 'Court', 'Student', 'What happened'].map((h, i) => (
                  <th
                    key={h}
                    scope="col"
                    className={`border-y border-line bg-offwhite px-4 py-2.5 ${i === 0 ? 'rounded-tl-xl border-l' : ''} ${i === 3 ? 'rounded-tr-xl border-r' : ''}`}
                  >
                    {h}
                  </th>
                ))}
              </tr>
            </thead>
            <tbody className="max-md:flex max-md:flex-col max-md:gap-3">
              {rows.map((row, index) => {
                const o = outcome(row, serverNow);
                const last = index === rows.length - 1;
                const cell = 'border-line bg-white px-4 py-3 md:border-b';
                return (
                  <tr
                    key={row.booking_id}
                    className="max-md:grid max-md:grid-cols-1 max-md:gap-1 max-md:rounded-xl max-md:border max-md:border-line max-md:bg-white max-md:p-4"
                  >
                    <td
                      className={`${cell} md:border-l max-md:p-0 max-md:font-semibold ${last ? 'md:rounded-bl-xl' : ''}`}
                    >
                      {whenLabel(row.start_time, serverNow)}
                    </td>
                    <td className={`${cell} max-md:p-0 max-md:text-slate`}>
                      {row.sport_name} · {row.venue_name}
                    </td>
                    <td className={`${cell} max-md:p-0`}>
                      <button
                        type="button"
                        onClick={() => setStudent({ id: row.user_id, name: row.full_name })}
                        className="rounded text-left font-semibold text-ink underline-offset-2 hover:text-au-red hover:underline"
                      >
                        {row.full_name}
                        <span className="sr-only">: show only their bookings</span>
                      </button>
                      {row.program && (
                        <span className="block text-sm text-slate">
                          {row.program.name}
                          {row.admission_year ? ` · ${row.admission_year}` : ''}
                        </span>
                      )}
                    </td>
                    <td
                      className={`${cell} md:border-r max-md:p-0 max-md:pt-1 ${last ? 'md:rounded-br-xl' : ''}`}
                    >
                      <span className="flex flex-wrap items-center gap-x-3 gap-y-1">
                        <Tag tone={o.tone} icon={o.icon} size="sm">
                          {o.label}
                        </Tag>
                        {o.extra && <span className="text-sm text-slate">{o.extra}</span>}
                      </span>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>

          <div className="mt-4 flex flex-wrap items-center justify-between gap-3">
            <p className="text-[0.9375rem] text-slate" aria-live="polite">
              Showing {rows.length} of {total} {RANGE_LABEL[preset]}
            </p>
            {history.hasNextPage && (
              <Button
                variant="secondary"
                size="sm"
                loading={history.isFetchingNextPage}
                onClick={() => void history.fetchNextPage()}
              >
                Show more
              </Button>
            )}
          </div>
        </>
      )}

      <section aria-labelledby="month-numbers" className="mt-10">
        <h2 id="month-numbers" className="mb-3 text-lg font-bold text-ink">
          {monthName} in numbers
        </h2>
        <MonthNumbers from={monthStart(today)} to={today} monthName={monthName} />
      </section>
    </div>
  );
}
