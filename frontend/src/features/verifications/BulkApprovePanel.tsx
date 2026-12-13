import { CalendarDays, Check, ChevronRight, Eye, X } from 'lucide-react';
import { useState } from 'react';
import { Banner, Button, IconButton, useToast } from '@/components/ui';
import { getErrorMessage } from '@/lib/api/errors';
import type { AdminStudent } from '@/lib/api/types';
import { cn } from '@/lib/cn';
import { formatShortDate } from '@/lib/time';
import { IdThumb, IdZoomSheet } from './IdPhoto';
import { useBulkApprove } from './queries';
import { studentName, programmeYear, renewalLabel } from './verificationModel';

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
 * photos first, and the exact count on the button ("Approve 4 students"). Everyone approved gets
 * the usual renewal date (approval date + 6 months, ADR-012); one-off dates are set one by one.
 */
export function BulkApprovePanel({ students, today, layout, onClose }: BulkApprovePanelProps) {
  const toast = useToast();
  const bulk = useBulkApprove();
  const [selected, setSelected] = useState<ReadonlySet<string>>(() => new Set());
  const [problem, setProblem] = useState<string | null>(null);
  const [preview, setPreview] = useState<AdminStudent | null>(null);

  const chosen = students.filter((s) => selected.has(s.id));
  const count = chosen.length;
  const allSelected = students.length > 0 && count === students.length;
  // Worked out by the server from today, so it is the same for every waiting student.
  const until = students[0]?.proposed_verified_until ?? null;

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
    try {
      const result = await bulk.mutateAsync({
        // The waiting queue only lists students whose photos are on file, so each has the time
        // of the photos the approver looked at (required by #41).
        students: chosen.flatMap((s) =>
          s.id_card_uploaded_at
            ? [{ user_id: s.id, expected_id_card_uploaded_at: s.id_card_uploaded_at }]
            : [],
        ),
        verified_until: null,
      });
      if (result.approved_count > 0) {
        toast.show({
          message: `Approved ${plural(result.approved_count)}`,
          icon: Check,
          tone: 'success',
        });
      }
      // Only a student whose photos changed after they were looked at is left out (#41).
      const changed = result.skipped.filter((s) => s.reason === 'PHOTOS_CHANGED').map((s) => s.id);
      if (changed.length > 0) {
        const names = students.filter((s) => changed.includes(s.id)).map((s) => studentName(s));
        setProblem(
          `${names.join(', ')} sent new photos after you looked, so they were not approved. Tap the name to check the new photos.`,
        );
      }
      if (changed.length > 0) {
        setSelected(new Set(changed));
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

      {until && (
        <p className="flex items-center gap-2 text-[0.9375rem] text-charcoal">
          <CalendarDays
            aria-hidden="true"
            size={18}
            strokeWidth={2}
            className="shrink-0 text-slate"
          />
          <span>
            Everyone you approve can book until{' '}
            <strong className="text-ink">{formatShortDate(until)}</strong>{' '}
            <span className="text-slate">({renewalLabel(until, today)})</span>
          </span>
        </p>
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
