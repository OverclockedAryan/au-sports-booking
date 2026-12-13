import { Eye } from 'lucide-react';
import { useState } from 'react';
import { Button, Radio, RadioGroup, Sheet, Textarea } from '@/components/ui';
import type { RejectionCode } from '@/lib/api/types';
import {
  cleanReason,
  firstName,
  REASON_MAX_LENGTH,
  REASON_MIN_LENGTH,
  REJECT_REASONS,
  visibleLength,
} from './verificationModel';

export interface RejectSheetProps {
  studentName: string;
  submitting: boolean;
  /** Called with the reason code and the exact message the student will read (sent as `reason`). */
  onReject: (reasonCode: RejectionCode, message: string) => void;
  onClose: () => void;
}

/**
 * AM05 "Why are you rejecting it?": five one-tap reasons, a short message for "Other", a preview
 * of exactly what the student will read, and a button that names the outcome.
 */
export function RejectSheet({ studentName, submitting, onReject, onClose }: RejectSheetProps) {
  const [reasonId, setReasonId] = useState<RejectionCode>('PHOTO_UNCLEAR');
  const [other, setOther] = useState('');
  const [error, setError] = useState<string | null>(null);
  const first = firstName(studentName);
  const reason = REJECT_REASONS.find((r) => r.code === reasonId)!;
  const message = reason.message ?? cleanReason(other);

  function submit() {
    if (visibleLength(message) < REASON_MIN_LENGTH) {
      setError(
        `Write a short message for ${first} (${REASON_MIN_LENGTH} to ${REASON_MAX_LENGTH} characters).`,
      );
      return;
    }
    onReject(reasonId, message);
  }

  return (
    <Sheet
      open
      onClose={onClose}
      role="alertdialog"
      title="Why are you rejecting it?"
      description="Pick one. The student sees this message and can send new photos."
      footer={
        <Button variant="danger" fullWidth loading={submitting} onClick={submit}>
          Reject and tell {first}
        </Button>
      }
    >
      <div className="flex flex-col gap-4 pt-2">
        <RadioGroup legend="Reason" hideLegend>
          {REJECT_REASONS.map((r) => (
            <Radio
              key={r.code}
              name="reject-reason"
              value={r.code}
              checked={reasonId === r.code}
              onChange={() => {
                setReasonId(r.code);
                setError(null);
              }}
              label={r.label}
              className="rounded-xl border border-line px-4 py-3 has-[:checked]:border-2 has-[:checked]:border-au-red has-[:checked]:bg-au-red-tint/60"
            />
          ))}
        </RadioGroup>
        {reasonId === 'OTHER' && (
          <Textarea
            label={`Message for ${first}`}
            hint="One or two short sentences: what's wrong and what to do."
            value={other}
            maxLength={REASON_MAX_LENGTH}
            onChange={(event) => {
              setOther(event.target.value);
              setError(null);
            }}
            error={error ?? undefined}
            required
          />
        )}
        <p className="flex items-start gap-3 rounded-xl bg-offwhite px-4 py-3 text-[0.9375rem] text-ink">
          <Eye
            aria-hidden="true"
            size={20}
            strokeWidth={2}
            className="mt-0.5 shrink-0 text-slate"
          />
          <span className={message ? undefined : 'text-slate'}>
            {message ? `${first} will see: “${message}”` : `${first} will see: your message`}
          </span>
        </p>
      </div>
    </Sheet>
  );
}
