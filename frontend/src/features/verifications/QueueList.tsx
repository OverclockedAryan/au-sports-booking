import { ChevronLeft, ChevronRight, Clock, Search } from 'lucide-react';
import { type ReactNode } from 'react';
import { Avatar, Button, Chip, controlClasses, Spinner } from '@/components/ui';
import type { AdminStudent } from '@/lib/api/types';
import { cn } from '@/lib/cn';
import { formatShortDate } from '@/lib/time';
import { StatusTag } from './ManagePanel';
import {
  FILTERS,
  MIN_SEARCH_LENGTH,
  programmeYear,
  studentName,
  waitedShort,
  type FilterId,
} from './verificationModel';

export interface QueueListProps {
  filter: FilterId;
  onFilter: (filter: FilterId) => void;
  counts: Record<FilterId, number | undefined>;
  query: string;
  onQuery: (query: string) => void;
  students: AdminStudent[] | undefined;
  /** Paging: `total` students match; this is page `page` of `pageSize`. */
  page: number;
  pageSize: number;
  total: number;
  onPage: (page: number) => void;
  loading: boolean;
  selectedId: string | null;
  onSelect: (id: string) => void;
  nowMs: number | null;
  /** What to show when the list is empty. */
  empty: ReactNode;
}

/** Left column of AD03 (and the mobile list): search, status chips with counts, students. */
export function QueueList({
  filter,
  onFilter,
  counts,
  query,
  onQuery,
  students,
  page,
  pageSize,
  total,
  onPage,
  loading,
  selectedId,
  onSelect,
  nowMs,
  empty,
}: QueueListProps) {
  const queryTooShort = query.trim().length > 0 && query.trim().length < MIN_SEARCH_LENGTH;
  const lastPage = Math.max(1, Math.ceil(total / pageSize));
  const first = (page - 1) * pageSize + 1;
  const last = Math.min(total, page * pageSize);
  return (
    <section
      aria-label="Students"
      className="overflow-hidden rounded-xl border border-line bg-white"
    >
      <div className="flex flex-col gap-3 border-b border-line p-3">
        <div className="relative">
          <Search
            aria-hidden="true"
            size={20}
            strokeWidth={2}
            className="pointer-events-none absolute top-1/2 left-3.5 -translate-y-1/2 text-slate"
          />
          <input
            type="search"
            value={query}
            onChange={(event) => onQuery(event.target.value)}
            aria-label="Search name or email"
            placeholder="Search name or email"
            className={cn(controlClasses, 'min-h-12 pl-11')}
          />
        </div>
        {queryTooShort && (
          <p className="text-sm text-slate" aria-live="polite">
            Type at least {MIN_SEARCH_LENGTH} letters to search.
          </p>
        )}
        <div className="flex flex-wrap gap-2" role="group" aria-label="Show students who are">
          {FILTERS.map((f) => (
            <Chip
              key={f.id}
              selected={filter === f.id}
              count={counts[f.id]}
              onClick={() => onFilter(f.id)}
            >
              {f.label}
            </Chip>
          ))}
        </div>
      </div>
      {loading ? (
        <div className="flex justify-center p-8 text-au-red">
          <Spinner label="Loading students" />
        </div>
      ) : !students || students.length === 0 ? (
        empty
      ) : (
        <ul className="max-h-[70dvh] overflow-y-auto">
          {students.map((student) => {
            const selected = student.id === selectedId;
            return (
              <li key={student.id} className="border-b border-line last:border-b-0">
                <button
                  type="button"
                  aria-current={selected ? 'true' : undefined}
                  onClick={() => onSelect(student.id)}
                  className={cn(
                    'flex w-full items-center gap-3 px-3 py-3 text-left transition-colors',
                    selected ? 'bg-au-red-tint' : 'hover:bg-offwhite',
                  )}
                >
                  <Avatar name={studentName(student)} tone="gold" />
                  <span className="min-w-0 flex-1">
                    <span className="block truncate font-semibold text-ink">
                      {studentName(student)}
                    </span>
                    <span className="block truncate text-sm text-slate">
                      {programmeYear(student)}
                    </span>
                  </span>
                  <RowTrailing student={student} filter={filter} nowMs={nowMs} />
                </button>
              </li>
            );
          })}
        </ul>
      )}
      {!loading && total > pageSize && (
        <nav
          aria-label="Pages of students"
          className="flex items-center justify-between gap-2 border-t border-line px-3 py-2"
        >
          <Button
            variant="ghost"
            size="sm"
            leadingIcon={ChevronLeft}
            disabled={page <= 1}
            onClick={() => onPage(page - 1)}
          >
            Previous
          </Button>
          <span className="text-sm text-slate tabular-nums">
            {first}–{last} of {total}
          </span>
          <Button
            variant="ghost"
            size="sm"
            trailingIcon={ChevronRight}
            disabled={page >= lastPage}
            onClick={() => onPage(page + 1)}
          >
            Next
          </Button>
        </nav>
      )}
    </section>
  );
}

function RowTrailing({
  student,
  filter,
  nowMs,
}: {
  student: AdminStudent;
  filter: FilterId;
  nowMs: number | null;
}) {
  if (filter === 'waiting') {
    if (!student.id_card_uploaded_at || nowMs === null) return null;
    const waited = waitedShort(student.id_card_uploaded_at, nowMs);
    return (
      <span className="flex shrink-0 items-center gap-1 text-sm text-slate">
        <Clock aria-hidden="true" size={15} strokeWidth={2} />
        <span className="sr-only">waiting </span>
        {waited}
      </span>
    );
  }
  if ((filter === 'approved' || filter === 'expiring') && student.verified_until) {
    return (
      <span className="shrink-0 text-right text-sm text-slate">
        until {formatShortDate(student.verified_until)}
      </span>
    );
  }
  return <StatusTag status={student.verification_status} />;
}
