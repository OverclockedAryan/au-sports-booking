import { Check, ChevronLeft, ChevronRight, Pencil, X } from 'lucide-react';
import { useEffect, useEffectEvent, useRef, useState } from 'react';
import { Avatar, Button, Card, Checkbox, IconButton, Segmented, useToast } from '@/components/ui';
import { isApiError } from '@/lib/api/client';
import { getErrorMessage } from '@/lib/api/errors';
import type { AdminStudent, IdCardSide, RejectionCode } from '@/lib/api/types';
import { cn } from '@/lib/cn';
import { CorrectDetailsForm } from './CorrectDetailsForm';
import { ExpiryLine } from './ExpiryLine';
import { IdPhoto, IdZoomSheet } from './IdPhoto';
import { useUpdateUserStatus } from './queries';
import { RejectSheet } from './RejectSheet';
import {
  studentName,
  firstName,
  programmeYear,
  sentLine,
  SOMEONE_ELSE_MESSAGE,
  waitedShort,
} from './verificationModel';

export interface ReviewPanelProps {
  student: AdminStudent;
  /** 0-based position in the waiting queue and the queue length ("1 of 7"). */
  index: number;
  total: number;
  layout: 'desktop' | 'mobile';
  nowMs: number | null;
  today: string | undefined;
  onPrevious: () => void;
  onNext: () => void;
  /** Just before an approve/reject is sent (so the page doesn't mistake our own for someone else's). */
  onDeciding: (id: string) => void;
  /** After approve/reject (or a 409): open the next student. */
  onDecided: () => void;
  /** The student sent new photos meanwhile: keep this student open (they move in the queue). */
  onKeep: () => void;
}

function isTypingTarget(target: EventTarget | null): boolean {
  if (!(target instanceof HTMLElement)) return false;
  return (
    target.isContentEditable ||
    target instanceof HTMLInputElement ||
    target instanceof HTMLTextAreaElement ||
    target instanceof HTMLSelectElement
  );
}

/**
 * Review one waiting student (AD03 desktop, AM04 mobile): photos, what they typed, the 3-point
 * checklist, the expiry the approval will set, "Reject…" and the green "Approve ID".
 * Desktop shortcuts: A approve · R reject · → next (← previous).
 */
export function ReviewPanel({
  student,
  index,
  total,
  layout,
  nowMs,
  today,
  onPrevious,
  onNext,
  onDeciding,
  onDecided,
  onKeep,
}: ReviewPanelProps) {
  const toast = useToast();
  const status = useUpdateUserStatus();
  const [checks, setChecks] = useState([false, false, false]);
  const [expiry, setExpiry] = useState<string | null>(null);
  const [editingExpiry, setEditingExpiry] = useState(false);
  const [expiryError, setExpiryError] = useState<string | null>(null);
  const [rejectOpen, setRejectOpen] = useState(false);
  const [zoomSide, setZoomSide] = useState<IdCardSide | null>(null);
  const [mobileSide, setMobileSide] = useState<IdCardSide>('front');
  const [correcting, setCorrecting] = useState(false);
  const expiryRef = useRef<HTMLInputElement>(null);
  // Bumped to move focus to the date field once it is on screen.
  const [focusExpiry, setFocusExpiry] = useState(0);
  useEffect(() => {
    if (focusExpiry > 0) expiryRef.current?.focus();
  }, [focusExpiry]);
  const desktop = layout === 'desktop';
  const name = studentName(student);
  const first = firstName(name);
  const details = programmeYear(student);
  const thisYear = Number((today ?? '2026').slice(0, 4));

  /** 409: another approver got there first. Tell the user and open the next student. */
  function handleStale() {
    toast.show({ message: SOMEONE_ELSE_MESSAGE, tone: 'danger' });
    setRejectOpen(false);
    onDecided();
  }

  /**
   * Set from the first A / Approve / Reject until the request settles. `status.isPending` only
   * arrives with a later render, so a quick second press would send a second PATCH, get a 409 and
   * be taken for someone else's decision (and skip a student).
   */
  const deciding = useRef(false);

  async function approve() {
    if (deciding.current) return;
    const until = expiry ?? student.proposed_verified_until;
    if (!until) {
      setExpiryError('Pick the date until which this student can book.');
      setFocusExpiry((n) => n + 1);
      return;
    }
    deciding.current = true;
    onDeciding(student.id);
    try {
      await status.mutateAsync({
        userId: student.id,
        input: {
          status: 'APPROVED',
          expected_status: 'PENDING',
          ...(expiry ? { verified_until: expiry } : {}),
          // Photos the student replaced after they were opened come back as 409 too.
          expected_id_card_uploaded_at: student.id_card_uploaded_at,
        },
      });
      toast.show({
        message: `Approved. ${first} will get an email.`,
        icon: Check,
        tone: 'success',
      });
      onDecided();
    } catch (error) {
      if (isApiError(error, 'INVALID_STATUS_TRANSITION')) {
        handleStale();
      } else if (isApiError(error, 'VERIFICATION_EXPIRY_REQUIRED')) {
        setExpiryError(getErrorMessage(error));
        setEditingExpiry(true);
        setFocusExpiry((n) => n + 1);
      } else if (isApiError(error, 'ID_PHOTOS_CHANGED')) {
        // Stay on this student: the list refetches, so the new photos show here.
        toast.show({ message: getErrorMessage(error), tone: 'danger' });
        onKeep();
      } else {
        toast.show({ message: getErrorMessage(error), tone: 'danger' });
      }
    } finally {
      deciding.current = false;
    }
  }

  async function reject(reasonCode: RejectionCode, message: string) {
    if (deciding.current) return;
    deciding.current = true;
    onDeciding(student.id);
    try {
      await status.mutateAsync({
        userId: student.id,
        input: {
          status: 'REVOKED',
          reason_code: reasonCode,
          reason: message,
          expected_status: 'PENDING',
        },
      });
      setRejectOpen(false);
      toast.show({ message: `Rejected. ${first} will get an email.` });
      onDecided();
    } catch (error) {
      if (isApiError(error, 'INVALID_STATUS_TRANSITION')) {
        handleStale();
      } else {
        toast.show({ message: getErrorMessage(error), tone: 'danger' });
      }
    } finally {
      deciding.current = false;
    }
  }

  const onShortcut = useEffectEvent((event: KeyboardEvent) => {
    if (event.defaultPrevented || event.ctrlKey || event.metaKey || event.altKey) return;
    if (isTypingTarget(event.target) || document.querySelector('[aria-modal="true"]')) return;
    const key = event.key.toLowerCase();
    if (key === 'a') {
      event.preventDefault();
      void approve();
    } else if (key === 'r') {
      event.preventDefault();
      setRejectOpen(true);
    } else if (event.key === 'ArrowRight') {
      event.preventDefault();
      onNext();
    } else if (event.key === 'ArrowLeft') {
      event.preventDefault();
      onPrevious();
    }
  });

  useEffect(() => {
    if (!desktop) return;
    const handler = (event: KeyboardEvent) => onShortcut(event);
    window.addEventListener('keydown', handler);
    return () => window.removeEventListener('keydown', handler);
  }, [desktop]);

  const checklist = [
    {
      label: desktop ? 'It is a real AU ID card' : 'Real AU ID card',
      description: desktop ? 'Logo, photo and hologram visible' : undefined,
    },
    {
      label: desktop ? 'Name matches' : `Name matches: ${name}`,
      description: desktop ? name : undefined,
    },
    {
      label: desktop ? 'Programme and year match' : `${details} matches`,
      description: desktop ? `Student said: ${details}` : undefined,
    },
  ];

  const checklistBox = (
    <div className={cn('rounded-xl p-4', desktop ? 'bg-offwhite' : 'border border-line bg-white')}>
      {desktop && <p className="mb-1 font-bold text-ink">Check these 3 things</p>}
      <fieldset>
        <legend className="sr-only">Check these 3 things</legend>
        {checklist.map((item, i) => (
          <Checkbox
            key={item.label}
            label={<span className="font-semibold">{item.label}</span>}
            description={item.description}
            checked={checks[i]}
            onChange={(event) =>
              setChecks((current) => current.map((v, j) => (j === i ? event.target.checked : v)))
            }
          />
        ))}
      </fieldset>
      {!correcting && (
        <Button
          variant="ghost"
          size="sm"
          leadingIcon={Pencil}
          className="mt-1"
          onClick={() => setCorrecting(true)}
        >
          Correct programme or year
        </Button>
      )}
    </div>
  );

  const expiryLine = (
    <ExpiryLine
      student={student}
      value={expiry}
      onChange={(value) => {
        setExpiry(value);
        setExpiryError(null);
      }}
      editing={editingExpiry}
      onEdit={setEditingExpiry}
      error={expiryError}
      minDate={today}
      inputRef={expiryRef}
    />
  );

  const sheets = (
    <>
      {rejectOpen && (
        <RejectSheet
          studentName={name}
          submitting={status.isPending}
          onReject={(code, message) => void reject(code, message)}
          onClose={() => setRejectOpen(false)}
        />
      )}
      {zoomSide && (
        <IdZoomSheet
          userId={student.id}
          name={name}
          detail={details}
          initialSide={zoomSide}
          onClose={() => setZoomSide(null)}
        />
      )}
    </>
  );

  const waited =
    student.id_card_uploaded_at && nowMs !== null
      ? waitedShort(student.id_card_uploaded_at, nowMs)
      : null;

  if (!desktop) {
    return (
      <div className="flex flex-col gap-4 pb-28">
        <div className="flex items-center justify-between">
          <p className="font-semibold text-slate">
            Student {index + 1} of {total}
          </p>
          {total > 1 && (
            <Button variant="ghost" size="sm" trailingIcon={ChevronRight} onClick={onNext}>
              Skip
            </Button>
          )}
        </div>
        <div className="flex items-center gap-3">
          <Avatar name={name} tone="gold" size="lg" />
          <div className="min-w-0">
            <h2 className="text-xl font-bold text-ink">{name}</h2>
            <p className="text-[0.9375rem] text-slate">
              {student.program?.name ?? 'No programme'} · joined {student.admission_year ?? '—'}
              {waited && ` · sent ${waited} ago`}
            </p>
          </div>
        </div>
        <Segmented
          options={[
            { value: 'front', label: 'Front' },
            { value: 'back', label: 'Back' },
          ]}
          value={mobileSide}
          onChange={setMobileSide}
          label="Which side of the ID card"
          fullWidth
        />
        <IdPhoto
          userId={student.id}
          name={name}
          side={mobileSide}
          zoomHint="Tap to zoom"
          caption={false}
          onZoom={() => setZoomSide(mobileSide)}
        />
        {checklistBox}
        {correcting && (
          <CorrectDetailsForm
            student={student}
            thisYear={thisYear}
            onDone={() => setCorrecting(false)}
          />
        )}
        {expiryLine}
        <div className="fixed inset-x-0 bottom-[calc(var(--spacing-tabbar)+env(safe-area-inset-bottom))] z-20 flex gap-6 border-t border-line bg-white px-4 py-3 lg:hidden">
          <Button
            variant="dangerOutline"
            leadingIcon={X}
            className="flex-1"
            onClick={() => setRejectOpen(true)}
          >
            Reject…
          </Button>
          <Button
            variant="success"
            leadingIcon={Check}
            className="flex-[1.6]"
            loading={status.isPending && !rejectOpen}
            onClick={() => void approve()}
          >
            Approve
          </Button>
        </div>
        {sheets}
      </div>
    );
  }

  return (
    <Card
      as="section"
      padding="lg"
      aria-labelledby="review-student-name"
      className="flex flex-col gap-5"
    >
      <div className="flex items-start gap-3">
        <Avatar name={name} tone="gold" size="lg" />
        <div className="min-w-0 flex-1">
          <h2 id="review-student-name" className="text-xl font-bold text-ink">
            {name}
          </h2>
          <p className="text-sm text-slate">
            {student.email} · {sentLine(student.id_card_uploaded_at, nowMs)}
          </p>
        </div>
        <div className="flex shrink-0 items-center gap-2">
          <span className="text-sm text-slate tabular-nums">
            Student {index + 1} of {total}
          </span>
          <IconButton
            icon={ChevronLeft}
            label="Previous student"
            variant="secondary"
            disabled={index === 0}
            onClick={onPrevious}
          />
          <IconButton
            icon={ChevronRight}
            label="Next student"
            variant="secondary"
            disabled={index >= total - 1}
            onClick={onNext}
          />
        </div>
      </div>

      <div className="grid grid-cols-2 gap-4">
        {(['front', 'back'] as const).map((side) => (
          <IdPhoto
            key={side}
            userId={student.id}
            name={name}
            side={side}
            zoomHint="Click to zoom"
            onZoom={() => setZoomSide(side)}
          />
        ))}
      </div>

      {checklistBox}
      {correcting && (
        <CorrectDetailsForm
          student={student}
          thisYear={thisYear}
          onDone={() => setCorrecting(false)}
        />
      )}
      {expiryLine}

      <div className="flex flex-wrap items-center gap-3 border-t border-line pt-4">
        <Button variant="dangerOutline" leadingIcon={X} onClick={() => setRejectOpen(true)}>
          Reject…
        </Button>
        <p className="ml-auto text-sm text-slate" aria-hidden="true">
          Keys: A approve · R reject · → next
        </p>
        <Button
          variant="success"
          leadingIcon={Check}
          loading={status.isPending && !rejectOpen}
          aria-keyshortcuts="A"
          onClick={() => void approve()}
        >
          Approve ID
        </Button>
      </div>
      {sheets}
    </Card>
  );
}
