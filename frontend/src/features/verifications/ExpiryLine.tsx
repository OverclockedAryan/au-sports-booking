import { CalendarDays } from 'lucide-react';
import { type RefObject } from 'react';
import { Button, Input, Tag } from '@/components/ui';
import type { AdminStudent } from '@/lib/api/types';
import { formatShortDate } from '@/lib/time';
import { sourceLabel } from './verificationModel';

export interface ExpiryLineProps {
  student: AdminStudent;
  /** The date the approver picked (overrides the suggestion), or null. */
  value: string | null;
  onChange: (value: string | null) => void;
  editing: boolean;
  onEdit: (editing: boolean) => void;
  error?: string | null;
  minDate?: string;
  inputRef?: RefObject<HTMLInputElement | null>;
}

/**
 * "If approved, access lasts until 30 Jun 2027 (from the re-check period)" + Change (AD03).
 * When no booking rule gives a date ("Not set yet"), the approver must pick one.
 */
export function ExpiryLine({
  student,
  value,
  onChange,
  editing,
  onEdit,
  error,
  minDate,
  inputRef,
}: ExpiryLineProps) {
  const suggested = student.proposed_verified_until;
  const chosen = value ?? suggested;
  const mustPick = suggested === null;
  const showInput = editing || mustPick;

  return (
    <div className="flex flex-col gap-2">
      <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[0.9375rem] text-charcoal">
        <CalendarDays
          aria-hidden="true"
          size={18}
          strokeWidth={2}
          className="shrink-0 text-slate"
        />
        <span>If approved, access lasts until</span>
        {chosen ? (
          <>
            <strong className="text-ink">{formatShortDate(chosen)}</strong>
            <span className="text-slate">
              ({value ? 'you picked this' : sourceLabel(student.proposed_verified_until_source)})
            </span>
          </>
        ) : (
          <Tag tone="amber" size="sm">
            Not set yet
          </Tag>
        )}
        {!mustPick && !editing && (
          <Button variant="ghost" size="sm" className="ml-auto" onClick={() => onEdit(true)}>
            Change
          </Button>
        )}
      </div>
      {showInput && (
        <Input
          ref={inputRef}
          type="date"
          label="Access lasts until"
          hint={
            mustPick
              ? 'No end-date rule is set in Booking rules yet, so pick the last day this student can book.'
              : 'Pick a different last day, for example for a repeat or gap year.'
          }
          value={value ?? suggested ?? ''}
          min={minDate}
          error={error ?? undefined}
          onChange={(event) => onChange(event.target.value || null)}
          wrapperClassName="max-w-xs"
        />
      )}
    </div>
  );
}
