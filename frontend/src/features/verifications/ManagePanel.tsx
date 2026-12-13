import {
  CalendarDays,
  CalendarX2,
  CircleCheck,
  CircleX,
  Clock,
  Eye,
  ImageOff,
  Pencil,
  ShieldOff,
  Trash2,
} from 'lucide-react';
import { useState } from 'react';
import { Permission } from '@/auth/permissions';
import { useCan } from '@/auth/useSession';
import {
  Avatar,
  Banner,
  Button,
  Card,
  ConfirmDialog,
  Input,
  Sheet,
  Tag,
  Textarea,
  useToast,
  type TagTone,
} from '@/components/ui';
import { getErrorMessage } from '@/lib/api/errors';
import type { AdminStudent, IdCardSide, VerificationStatus } from '@/lib/api/types';
import { formatShortDate, minutesBetween } from '@/lib/time';
import { CorrectDetailsForm } from './CorrectDetailsForm';
import { IdPhoto, IdZoomSheet } from './IdPhoto';
import { useDeleteIdPhotos, useUpdateUserStatus, useUpdateVerification } from './queries';
import {
  cleanReason,
  studentName,
  firstName,
  programmeYear,
  REASON_MAX_LENGTH,
  REASON_MIN_LENGTH,
  visibleLength,
} from './verificationModel';

const STATUS_TAG: Record<
  VerificationStatus,
  { label: string; tone: TagTone; icon: typeof CircleCheck }
> = {
  APPROVED: { label: 'Approved', tone: 'green', icon: CircleCheck },
  PENDING: { label: 'Waiting', tone: 'amber', icon: Clock },
  REVOKED: { label: 'Rejected', tone: 'danger', icon: CircleX },
  EXPIRED: { label: 'Expired', tone: 'neutral', icon: CalendarX2 },
};

export function StatusTag({ status }: { status: VerificationStatus }) {
  const { label, tone, icon } = STATUS_TAG[status];
  return (
    <Tag tone={tone} icon={icon} size="sm">
      {label}
    </Tag>
  );
}

export interface ManagePanelProps {
  student: AdminStudent;
  today: string | undefined;
  layout: 'desktop' | 'mobile';
}

/**
 * A student who isn't waiting (approved / rejected / expired): correct programme or year, set or
 * extend the end date, revoke access (with a reason) and — Super admin only — delete ID photos.
 */
export function ManagePanel({ student, today, layout }: ManagePanelProps) {
  const toast = useToast();
  const canDeletePhotos = useCan(Permission.DELETE_ID_PHOTOS);
  const verification = useUpdateVerification();
  const [correcting, setCorrecting] = useState(false);
  const [editingDate, setEditingDate] = useState(false);
  const [date, setDate] = useState(student.verified_until ?? '');
  const [dateError, setDateError] = useState<string | null>(null);
  const [revokeOpen, setRevokeOpen] = useState(false);
  const [deleteOpen, setDeleteOpen] = useState(false);
  const [zoomSide, setZoomSide] = useState<IdCardSide | null>(null);
  const status = student.verification_status;
  const hasPhotos = student.has_front_photo || student.has_back_photo;
  const name = studentName(student);
  const thisYear = Number((today ?? '2026').slice(0, 4));
  const daysLeft =
    status === 'APPROVED' && student.verified_until && today
      ? Math.round(
          minutesBetween(`${today}T00:00:00Z`, `${student.verified_until}T00:00:00Z`) / 1440,
        )
      : null;
  const dateAction =
    status === 'EXPIRED'
      ? 'Extend access'
      : student.verified_until
        ? 'Change end date'
        : 'Set end date';

  async function saveDate() {
    if (!date) {
      setDateError('Pick the last day this student can book.');
      return;
    }
    if (today && date < today) {
      setDateError('Pick today or a later date.');
      return;
    }
    try {
      await verification.mutateAsync({ userId: student.id, input: { verified_until: date } });
      toast.show({
        message: `${name} can book until ${formatShortDate(date)}.`,
        tone: 'success',
      });
      setEditingDate(false);
    } catch (error) {
      setDateError(getErrorMessage(error));
    }
  }

  return (
    <Card
      as="section"
      padding="lg"
      aria-labelledby="manage-student-name"
      className={layout === 'mobile' ? 'flex flex-col gap-5' : 'flex flex-col gap-5'}
    >
      <div className="flex items-start gap-3">
        <Avatar name={name} tone="gold" size="lg" />
        <div className="min-w-0 flex-1">
          <h2 id="manage-student-name" className="text-xl font-bold text-ink">
            {name}
          </h2>
          <p className="truncate text-sm text-slate">{student.email}</p>
          <div className="mt-1.5 flex flex-wrap gap-2">
            <StatusTag status={status} />
            {daysLeft !== null && daysLeft <= 30 && (
              <Tag tone="amber" size="sm" icon={Clock}>
                Ends in {daysLeft} day{daysLeft === 1 ? '' : 's'}
              </Tag>
            )}
          </div>
        </div>
      </div>

      <dl className="grid gap-x-6 gap-y-3 sm:grid-cols-3">
        <div>
          <dt className="text-sm text-slate">Programme</dt>
          <dd className="font-semibold text-ink">{student.program?.name ?? 'Not given'}</dd>
        </div>
        <div>
          <dt className="text-sm text-slate">Admission year</dt>
          <dd className="font-semibold text-ink">{student.admission_year ?? 'Not given'}</dd>
        </div>
        <div>
          <dt className="text-sm text-slate">
            {status === 'EXPIRED' ? 'Access ended' : 'Access until'}
          </dt>
          <dd className="font-semibold text-ink">
            {student.verified_until ? formatShortDate(student.verified_until) : 'No end date'}
          </dd>
        </div>
      </dl>

      {status === 'REVOKED' && student.rejection?.message && (
        <p className="flex items-start gap-3 rounded-xl bg-offwhite px-4 py-3 text-[0.9375rem] text-ink">
          <Eye
            aria-hidden="true"
            size={20}
            strokeWidth={2}
            className="mt-0.5 shrink-0 text-slate"
          />
          <span>
            {firstName(name)} was told: &ldquo;{student.rejection.message}&rdquo;
          </span>
        </p>
      )}

      {hasPhotos ? (
        <div className="grid grid-cols-2 gap-3">
          {(['front', 'back'] as const).map((side) => (
            <IdPhoto
              key={side}
              userId={student.id}
              name={name}
              side={side}
              zoomHint={layout === 'desktop' ? 'Click to zoom' : 'Tap to zoom'}
              onZoom={() => setZoomSide(side)}
            />
          ))}
        </div>
      ) : (
        <p className="flex items-center gap-2 text-[0.9375rem] text-slate">
          <ImageOff aria-hidden="true" size={18} strokeWidth={2} />
          No ID photos stored for this student.
        </p>
      )}

      {correcting && (
        <CorrectDetailsForm
          student={student}
          thisYear={thisYear}
          onDone={() => setCorrecting(false)}
        />
      )}

      {editingDate && (
        <div className="flex flex-col gap-3 rounded-xl border border-line p-4">
          <Input
            type="date"
            label="Last day this student can book"
            hint={
              status === 'EXPIRED' ? 'A date in the future gives them access again.' : undefined
            }
            value={date}
            min={today}
            error={dateError ?? undefined}
            onChange={(event) => {
              setDate(event.target.value);
              setDateError(null);
            }}
            wrapperClassName="max-w-xs"
          />
          <div className="flex flex-wrap gap-2">
            <Button size="sm" loading={verification.isPending} onClick={() => void saveDate()}>
              Save date
            </Button>
            <Button size="sm" variant="secondary" onClick={() => setEditingDate(false)}>
              Cancel
            </Button>
          </div>
        </div>
      )}

      <div className="flex flex-wrap gap-2 border-t border-line pt-4">
        {!correcting && (
          <Button
            variant="secondary"
            size="sm"
            leadingIcon={Pencil}
            onClick={() => setCorrecting(true)}
          >
            Correct programme or year
          </Button>
        )}
        {(status === 'APPROVED' || status === 'EXPIRED') && !editingDate && (
          <Button
            variant="secondary"
            size="sm"
            leadingIcon={CalendarDays}
            onClick={() => {
              setDate(student.verified_until ?? '');
              setEditingDate(true);
            }}
          >
            {dateAction}
          </Button>
        )}
        {status === 'APPROVED' && (
          <Button
            variant="dangerOutline"
            size="sm"
            leadingIcon={ShieldOff}
            onClick={() => setRevokeOpen(true)}
          >
            Revoke access…
          </Button>
        )}
        {canDeletePhotos && hasPhotos && (
          <Button
            variant="dangerOutline"
            size="sm"
            leadingIcon={Trash2}
            onClick={() => setDeleteOpen(true)}
          >
            Delete ID photos…
          </Button>
        )}
      </div>

      {revokeOpen && <RevokeSheet student={student} onClose={() => setRevokeOpen(false)} />}
      {deleteOpen && <DeletePhotosSheet student={student} onClose={() => setDeleteOpen(false)} />}
      {zoomSide && (
        <IdZoomSheet
          userId={student.id}
          name={name}
          detail={programmeYear(student)}
          initialSide={zoomSide}
          onClose={() => setZoomSide(null)}
        />
      )}
    </Card>
  );
}

function RevokeSheet({ student, onClose }: { student: AdminStudent; onClose: () => void }) {
  const toast = useToast();
  const update = useUpdateUserStatus();
  const [reason, setReason] = useState('');
  const [error, setError] = useState<string | null>(null);
  const name = studentName(student);
  const first = firstName(name);

  async function submit() {
    const message = cleanReason(reason);
    if (visibleLength(message) < REASON_MIN_LENGTH) {
      setError(
        `Write the reason ${first} will see (${REASON_MIN_LENGTH} to ${REASON_MAX_LENGTH} characters).`,
      );
      return;
    }
    try {
      await update.mutateAsync({
        userId: student.id,
        input: { status: 'REVOKED', reason_code: 'OTHER', reason: message },
      });
      toast.show({
        message: `${name}'s access was revoked. Their bookings were cancelled and we've emailed them why.`,
      });
      onClose();
    } catch (e) {
      setError(getErrorMessage(e));
    }
  }

  return (
    <Sheet
      open
      onClose={onClose}
      role="alertdialog"
      title={`Revoke ${first}'s access?`}
      description={`${first} won't be able to book. They can send new ID photos to ask for access again.`}
      footer={
        <>
          <Button variant="danger" loading={update.isPending} onClick={() => void submit()}>
            Revoke access and tell {first}
          </Button>
          <Button variant="secondary" onClick={onClose}>
            Keep access
          </Button>
        </>
      }
    >
      <div className="flex flex-col gap-4 pt-2">
        {/* TODO(contract): no endpoint gives the number of bookings this would cancel, so the
            consequence is described without a count. */}
        <ul className="list-disc space-y-1.5 pl-5 text-ink">
          <li>
            Every booking of theirs that hasn&apos;t ended yet is cancelled, including a game in
            progress, and goes back to their daily limit.
          </li>
          <li>
            {first} gets an email that their access was revoked, with your reason, and an email
            about the cancelled bookings.
          </li>
        </ul>
        <Textarea
          label={`Reason ${first} will see`}
          hint="It is shown in the app and sent by email."
          value={reason}
          maxLength={REASON_MAX_LENGTH}
          onChange={(event) => {
            setReason(event.target.value);
            setError(null);
          }}
          error={error ?? undefined}
          required
        />
        {reason.trim() && (
          <p className="flex items-start gap-3 rounded-xl bg-offwhite px-4 py-3 text-[0.9375rem] text-ink">
            <Eye
              aria-hidden="true"
              size={20}
              strokeWidth={2}
              className="mt-0.5 shrink-0 text-slate"
            />
            <span>
              {first} will see: &ldquo;{reason.trim()}&rdquo;
            </span>
          </p>
        )}
      </div>
    </Sheet>
  );
}

function DeletePhotosSheet({ student, onClose }: { student: AdminStudent; onClose: () => void }) {
  const toast = useToast();
  const remove = useDeleteIdPhotos();
  const [error, setError] = useState<string | null>(null);
  const name = studentName(student);
  const first = firstName(name);

  // api-design.md: APPROVED / PENDING students go back to /onboarding (an APPROVED one loses
  // access and their bookings); REVOKED / EXPIRED students keep their status and only lose photos.
  const status = student.verification_status;
  const endsAccess = status === 'APPROVED' || status === 'PENDING';

  async function submit() {
    try {
      await remove.mutateAsync(student.id);
      toast.show({
        message:
          status === 'APPROVED'
            ? `${name}'s ID photos were deleted. Their bookings were cancelled and we've emailed them.`
            : `${name}'s ID photos were deleted.`,
      });
      onClose();
    } catch (e) {
      setError(getErrorMessage(e));
    }
  }

  return (
    <ConfirmDialog
      open
      title={`Delete ${first}'s ID photos?`}
      confirmLabel={endsAccess ? 'Delete photos and end access' : 'Delete photos'}
      cancelLabel="Keep photos"
      loading={remove.isPending}
      onConfirm={() => void submit()}
      onCancel={onClose}
      body={
        <>
          <p className="text-slate">
            Only do this when the student asks for it. Until then, photos are kept so staff can
            re-check the student.
          </p>
          {error && <Banner tone="danger" text={error} />}
          <ul className="list-disc space-y-1.5 pl-5 text-ink">
            <li>Both photos are deleted for good. This can&apos;t be undone.</li>
            {endsAccess ? (
              <li>
                {first} goes back to waiting: their access end date and photo consent are cleared,
                and they have to send new ID photos before booking again.
              </li>
            ) : (
              <li>
                {first} stays {status === 'EXPIRED' ? 'expired' : 'rejected'} and still can&apos;t
                book. Their photo consent is cleared, and they have to send new ID photos to be
                checked again.
              </li>
            )}
            {status === 'APPROVED' && (
              <li>
                Every booking of theirs that hasn&apos;t ended yet is cancelled and goes back to
                their daily limit. {first} gets an email about it.
              </li>
            )}
          </ul>
        </>
      }
    />
  );
}
