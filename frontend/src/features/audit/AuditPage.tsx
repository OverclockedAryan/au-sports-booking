import { useInfiniteQuery } from '@tanstack/react-query';
import { ListChecks } from 'lucide-react';
import { useState } from 'react';
import {
  Avatar,
  Banner,
  Button,
  Card,
  EmptyState,
  Input,
  PageHeader,
  Select,
  Skeleton,
} from '@/components/ui';
import { whenLabel } from '@/features/history/dates';
import { useStaff } from '@/features/staff/queries';
import { getAuditLogs } from '@/lib/api/endpoints';
import { getErrorMessage } from '@/lib/api/errors';
import { queryKeys } from '@/lib/api/queryKeys';
import type { AuditParams } from '@/lib/api/types';
import { ACTION_LABELS, actionLabel, changeLines } from './auditCopy';

const PAGE_SIZE = 25;

/** Activity log (Super admin): who changed what and when, with before / after in plain words. */
export default function AuditPage() {
  const staff = useStaff();
  const [actor, setActor] = useState('');
  const [action, setAction] = useState('');
  const [from, setFrom] = useState('');
  const [to, setTo] = useState('');
  const params: AuditParams = {
    actor_id: actor || undefined,
    action_type: action || undefined,
    from_date: from || undefined,
    to_date: to || undefined,
  };
  const log = useInfiniteQuery({
    queryKey: queryKeys.admin.audit(params),
    queryFn: ({ pageParam, signal }) =>
      getAuditLogs({ ...params, page: pageParam, page_size: PAGE_SIZE }, { signal }),
    initialPageParam: 1,
    getNextPageParam: (last) =>
      last.page * last.page_size < last.total ? last.page + 1 : undefined,
    staleTime: 15_000,
  });
  const rows = log.data?.pages.flatMap((p) => p.items) ?? [];
  const total = log.data?.pages[0]?.total ?? 0;
  const filtered = Boolean(actor || action || from || to);

  return (
    <div>
      <PageHeader
        title="Activity log"
        subtitle="Every change made by staff: who did what, and when."
      />

      <div className="mb-5 grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <Select
          label="Who"
          value={actor}
          onChange={(e) => setActor(e.target.value)}
          options={[
            { value: '', label: 'Everyone' },
            ...(staff.data ?? []).map((m) => ({ value: m.id, label: m.full_name ?? m.email })),
          ]}
        />
        <Select
          label="What"
          value={action}
          onChange={(e) => setAction(e.target.value)}
          options={[
            { value: '', label: 'All changes' },
            ...Object.entries(ACTION_LABELS).map(([value, label]) => ({ value, label })),
          ]}
        />
        <Input label="From" type="date" value={from} onChange={(e) => setFrom(e.target.value)} />
        <Input label="To" type="date" value={to} onChange={(e) => setTo(e.target.value)} />
      </div>

      {log.isPending ? (
        <div className="flex flex-col gap-2" aria-busy="true">
          <Skeleton className="h-20 rounded-xl" />
          <Skeleton className="h-20 rounded-xl" />
        </div>
      ) : log.error ? (
        <Banner
          tone="danger"
          title="We couldn't load the activity log"
          text={getErrorMessage(log.error)}
          action={
            <Button size="sm" variant="secondary" onClick={() => void log.refetch()}>
              Try again
            </Button>
          }
        />
      ) : rows.length === 0 ? (
        <EmptyState
          icon={ListChecks}
          title={filtered ? 'Nothing matches these filters' : 'No changes yet'}
          text={
            filtered ? 'Try other dates or "Everyone".' : 'Changes staff make will show up here.'
          }
          action={
            filtered ? (
              <Button
                variant="secondary"
                onClick={() => {
                  setActor('');
                  setAction('');
                  setFrom('');
                  setTo('');
                }}
              >
                Clear filters
              </Button>
            ) : undefined
          }
        />
      ) : (
        <>
          <Card padding="none" className="overflow-hidden">
            <ol aria-label="Changes, newest first">
              {rows.map((row) => {
                const lines = changeLines(row.details);
                const reason = typeof row.details.reason === 'string' ? row.details.reason : null;
                return (
                  <li
                    key={row.id}
                    className="flex gap-3 border-t border-line px-4 py-4 first:border-t-0 md:px-5"
                  >
                    <Avatar
                      name={row.actor_name ?? 'System'}
                      tone="gold"
                      size="sm"
                      className="mt-0.5"
                    />
                    <div className="min-w-0 flex-1">
                      <p className="text-ink">{row.summary}</p>
                      <p className="mt-0.5 text-[0.9375rem] text-slate">
                        <time dateTime={row.created_at}>{whenLabel(row.created_at)}</time> ·{' '}
                        {actionLabel(row.action_type)}
                      </p>
                      {(lines.length > 0 || reason) && (
                        <ul className="mt-2 flex flex-col gap-0.5 rounded-lg bg-offwhite px-3 py-2 text-[0.9375rem] text-charcoal">
                          {lines.map((line) => (
                            <li key={line}>{line}</li>
                          ))}
                          {reason && <li>Reason: {reason}</li>}
                        </ul>
                      )}
                    </div>
                  </li>
                );
              })}
            </ol>
          </Card>
          <div className="mt-4 flex flex-wrap items-center justify-between gap-3">
            <p className="text-[0.9375rem] text-slate" aria-live="polite">
              Showing {rows.length} of {total}
            </p>
            {log.hasNextPage && (
              <Button
                variant="secondary"
                size="sm"
                loading={log.isFetchingNextPage}
                onClick={() => void log.fetchNextPage()}
              >
                Show more
              </Button>
            )}
          </div>
        </>
      )}
    </div>
  );
}
