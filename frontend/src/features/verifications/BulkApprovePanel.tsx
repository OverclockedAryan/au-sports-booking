import { Check, ChevronRight, Eye, X } from 'lucide-react';
import { useState } from 'react';
import { Banner, Button, IconButton, Input, useToast } from '@/components/ui';
import { getErrorMessage } from '@/lib/api/errors';
import type { AdminStudent } from '@/lib/api/types';
import { cn } from '@/lib/cn';
import { IdThumb, IdZoomSheet } from './IdPhoto';
import { useBulkApprove } from './queries';
import { studentName, programmeYear } from './verificationModel';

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

  // Students the server could not give an end date to (`needs_verified_until`): the panel then
  // asks for one date and approves just these with a second call.
  const [needDate, setNeedDate] = useState<readonly string[]>([]);
  const askingForDate = needDate.length > 0;
  const rows = askingForDate ? students.filter((s) => needDate.includes(s.id)) : students;
  const chosen = rows.filter((s) => selected.has(s.id));
  const count = chosen.length;
  const allSelected = rows.length > 0 && count === rows.length;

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
    if (askingForDate && !date) {
      setDateError('Pick the last day these students can book.');
      return;
    }
    try {
      const result = await bulk.mutateAsync({
        students: chosen.map((s) => ({
          user_id: s.id,
          expected_id_card_uploaded_at: s.id_card_uploaded_at,
        })),
        verified_until: askingForDate ? date : null,
      });
      if (result.approved.length > 0) {
        toast.show({
          message: `Approved ${plural(result.approved.length)}`,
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
      if (result.needs_verified_until.length > 0) {
        setNeedDate(result.needs_verified_until);
        setSelected(new Set(result.needs_verified_until));
        setDateError(null);
      } else if (changed.length > 0) {
        setNeedDate([]);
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
          onClick={() => setSelected(allSelected ? new Set() : new Set(rows.map((s) => s.id)))}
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
      {askingForDate && (
        <Banner
          tone="warn"
          text={`${plural(needDate.length)} need${needDate.length === 1 ? 's' : ''} an end date before they can be approved`}
        />
      )}

      <ul className="flex flex-col gap-3">
        {rows.map((student) => {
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

      {askingForDate && (
        <Input
          type="date"
          label="Access lasts until"
          hint="No end date could be worked out for these students. This date is used for all of them."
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
          {askingForDate ? `Approve these ${count}` : `Approve ${plural(count)}`}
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
