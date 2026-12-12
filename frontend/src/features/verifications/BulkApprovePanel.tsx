import { Check, ChevronRight, Eye, X } from 'lucide-react';
import { useState } from 'react';
import { Banner, Button, IconButton, Input, useToast } from '@/components/ui';
import { getErrorMessage } from '@/lib/api/errors';
import type { AdminStudent } from '@/lib/api/types';
import { cn } from '@/lib/cn';
import { IdThumb, IdZoomSheet } from './IdPhoto';
import { useBulkApprove } from './queries';
import { programmeYear, studentName } from './verificationModel';

export interface BulkApprovePanelProps {
  students: AdminStudent[];
  today: string | undefined;
  layout: 'desktop' | 'mobile';
  onClose: () => void;
}

function plural(n: number) {
  return `${n} student${n === 1 ? '' : 's'}`;
}

/**
 * "Approve several at once" (AM06): photo thumbnails with checkboxes, a reminder to look at the
 * photos first, and the exact count on the button ("Approve 4 students").
 */
export function BulkApprovePanel({ students, today, layout, onClose }: BulkApprovePanelProps) {
  const toast = useToast();
  const bulk = useBulkApprove();
  const [selected, setSelected] = useState<ReadonlySet<string>>(() => new Set());
  const [date, setDate] = useState('');
  const [dateError, setDateError] = useState<string | null>(null);
  const [problem, setProblem] = useState<string | null>(null);
  const [preview, setPreview] = useState<AdminStudent | null>(null);

  const chosen = students.filter((s) => selected.has(s.id));
  const count = chosen.length;
  // When no booking rule gives an end date, one date is needed (and is used for everyone picked).
  const needsDate = chosen.some((s) => s.proposed_verified_until === null);
  const allSelected = students.length > 0 && count === students.length;

  function toggle(id: string, on: boolean) {
    setSelected((current) => {
      const next = new Set(current);
      if (on) next.add(id);
      else next.delete(id);
      return next;
    });
  }

  async function approve() {
    setProblem(null);
    if (count === 0) return;
    if (needsDate && !date) {
      setDateError('Pick the last day these students can book.');
      return;
    }
    try {
      const result = await bulk.mutateAsync({
        user_ids: chosen.map((s) => s.id),
        verified_until: needsDate ? date : null,
      });
      if (result.approved.length > 0) {
        toast.show({
          message: `${plural(result.approved.length)} approved. We've emailed them.`,
          icon: Check,
          tone: 'success',
        });
      }
      if (result.needs_verified_until.length > 0) {
        const names = students
          .filter((s) => result.needs_verified_until.includes(s.id))
          .map((s) => studentName(s));
        setSelected(new Set(result.needs_verified_until));
        setProblem(
          `${names.join(', ')} ${names.length === 1 ? 'was' : 'were'} not approved because no end date could be worked out. Pick a date and try again.`,
        );
      } else {
        onClose();
      }
    } catch (error) {
      setProblem(getErrorMessage(error));
    }
  }

  return (
    <section aria-labelledby="bulk-title" className="flex flex-col gap-4 pb-28 lg:pb-0">
      <div className="flex items-center gap-2">
        <IconButton icon={X} label="Stop selecting" onClick={onClose} className="-ml-2" />
        <h2 id="bulk-title" className="flex-1 text-xl font-bold text-ink">
          Select students
        </h2>
        <Button
          variant="ghost"
          size="sm"
          onClick={() => setSelected(allSelected ? new Set() : new Set(students.map((s) => s.id)))}
        >
          {allSelected ? 'Clear all' : 'Select all'}
        </Button>
      </div>

      <Banner
        tone="gold"
        icon={Eye}
        text="Only tick students whose photos you have looked at. Tap a name to see their photos."
      />
      {problem && <Banner tone="warn" text={problem} />}

      <ul className="flex flex-col gap-3">
        {students.map((student) => {
          const checked = selected.has(student.id);
          return (
            <li
              key={student.id}
              className={cn(
                'flex items-center gap-2 rounded-xl border py-2 pr-2 pl-1 transition-colors',
                checked ? 'border-green-line bg-green-tint' : 'border-line bg-white',
              )}
            >
              <label className="flex size-11 shrink-0 cursor-pointer items-center justify-center">
                <input
                  type="checkbox"
                  checked={checked}
                  onChange={(event) => toggle(student.id, event.target.checked)}
                  className="size-6 cursor-pointer accent-au-red"
                />
                <span className="sr-only">Select {studentName(student)}</span>
              </label>
              <IdThumb userId={student.id} />
              <button
                type="button"
                onClick={() => setPreview(student)}
                className="flex min-h-11 min-w-0 flex-1 items-center gap-2 rounded-lg px-2 text-left hover:bg-black/5"
              >
                <span className="min-w-0 flex-1">
                  <span className="block truncate font-semibold text-ink">
                    {studentName(student)}
                  </span>
                  <span className="block truncate text-sm text-slate">
                    {programmeYear(student)}
                  </span>
                </span>
                <ChevronRight
                  aria-hidden="true"
                  size={20}
                  strokeWidth={2}
                  className="shrink-0 text-slate"
                />
                <span className="sr-only">, see photos</span>
              </button>
            </li>
          );
        })}
      </ul>

      {needsDate && (
        <Input
          type="date"
          label="Access lasts until"
          hint="No end-date rule is set in Booking rules yet. This date is used for every student you approve now."
          value={date}
          min={today}
          error={dateError ?? undefined}
          onChange={(event) => {
            setDate(event.target.value);
            setDateError(null);
          }}
          wrapperClassName="max-w-xs"
        />
      )}

      <div
        className={cn(
          'flex items-center justify-between gap-4 border-t border-line bg-white px-4 py-3',
          layout === 'mobile'
            ? 'fixed inset-x-0 bottom-[calc(var(--spacing-tabbar)+env(safe-area-inset-bottom))] z-20'
            : 'sticky bottom-0 rounded-xl border',
        )}
      >
        <p className="font-semibold text-ink" aria-live="polite">
          {count} selected
        </p>
        <Button
          variant="success"
          leadingIcon={Check}
          disabled={count === 0}
          loading={bulk.isPending}
          onClick={() => void approve()}
        >
          Approve {plural(count)}
        </Button>
      </div>

      {preview && (
        <IdZoomSheet
          userId={preview.id}
          name={studentName(preview)}
          detail={programmeYear(preview)}
          initialSide="front"
          onClose={() => setPreview(null)}
        />
      )}
    </section>
  );
}
