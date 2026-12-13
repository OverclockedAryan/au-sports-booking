import { CalendarCheck, CalendarX2, CircleAlert, CircleCheck, Users } from 'lucide-react';
import { useRef } from 'react';
import { Banner, Button, Sheet, useToast } from '@/components/ui';
import { isApiError, useCancelBooking, useQuota } from '@/lib/api';
import type { Booking } from '@/lib/api/types';
import { formatDate, formatTime } from '@/lib/time';
import { cancelErrorMessage, remainingFor } from '@/features/booking/bookingUtils';

export interface CancelSpotSheetProps {
  /** The booking to cancel; null = closed. */
  booking: Booking | null;
  onClose: () => void;
}

/** Errors that mean "this can't be cancelled any more": close and explain in a toast. */
const FINAL_ERRORS = ['CANCELLATION_WINDOW_CLOSED', 'FEATURE_DISABLED', 'NOT_FOUND'] as const;

/**
 * S10 "Cancel your 2:00 PM spot?" — says what happens next (the spot goes back to other students,
 * the booking goes back to today's limit). "Yes, cancel my spot" / "Keep my spot" (focused first).
 */
export function CancelSpotSheet({ booking, onClose }: CancelSpotSheetProps) {
  const toast = useToast();
  const cancel = useCancelBooking();
  const quotaQuery = useQuota();
  const keepRef = useRef<HTMLButtonElement>(null);

  function close() {
    cancel.reset();
    onClose();
  }

  if (!booking) return null;
  const time = formatTime(booking.start_time);
  const left = remainingFor(quotaQuery.data, booking);
  const backLine = left
    ? `You get the booking back — ${Math.min(left.limit, left.remaining + 1)} left today.`
    : `You get the booking back for ${formatDate(booking.booking_date)}.`;

  function confirm(target: Booking) {
    cancel.mutate(
      { bookingId: target.id },
      {
        onSuccess: () => {
          toast.show({ message: `Your ${time} spot is cancelled.`, icon: CircleCheck });
          close();
        },
        onError: (error) => {
          if (FINAL_ERRORS.some((code) => isApiError(error, code))) {
            toast.show({ message: cancelErrorMessage(error), icon: CircleAlert, tone: 'danger' });
            close();
          }
        },
      },
    );
  }

  return (
    <Sheet
      open
      onClose={close}
      role="alertdialog"
      size="sm"
      initialFocusRef={keepRef}
      title={
        <>
          <span className="mb-4 flex size-14 items-center justify-center rounded-full bg-au-red-tint text-danger">
            <CalendarX2 aria-hidden="true" size={28} strokeWidth={2} />
          </span>
          <span className="font-display text-2xl md:text-[1.75rem]">Cancel your {time} spot?</span>
        </>
      }
      footer={
        <>
          <Button variant="danger" loading={cancel.isPending} onClick={() => confirm(booking)}>
            Yes, cancel my spot
          </Button>
          <Button ref={keepRef} variant="secondary" onClick={close} disabled={cancel.isPending}>
            Keep my spot
          </Button>
        </>
      }
    >
      <ul className="flex flex-col gap-3 text-base text-charcoal">
        <li className="flex items-start gap-3">
          <Users
            aria-hidden="true"
            size={22}
            strokeWidth={2}
            className="mt-px shrink-0 text-slate"
          />
          {booking.capacity > 1
            ? 'Your spot goes back to other students.'
            : 'The court goes back to other students.'}
        </li>
        <li className="flex items-start gap-3">
          <CalendarCheck
            aria-hidden="true"
            size={22}
            strokeWidth={2}
            className="mt-px shrink-0 text-slate"
          />
          {backLine}
        </li>
      </ul>
      {cancel.isError && (
        <Banner tone="danger" className="mt-4" text={cancelErrorMessage(cancel.error)} />
      )}
    </Sheet>
  );
}
