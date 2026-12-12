import {
  Ban,
  Check,
  ChevronRight,
  CircleCheck,
  Clock,
  MapPin,
  MessageCircle,
  Undo2,
  Users,
  UserX,
  X,
} from 'lucide-react';
import { Link } from 'react-router';
import { Button, Card, Tag, type TagTone } from '@/components/ui';
import type { Booking, BookingStatus, IsoDate } from '@/lib/api/types';
import { officeReasonForStudent } from '@/lib/cancellationReason';
import { cn } from '@/lib/cn';
import { formatTime, toIstDateString } from '@/lib/time';
import {
  dayLabel,
  formatWhen,
  playersText,
  spotsLeftOf,
  type CancelInfo,
} from '@/features/booking/bookingUtils';
import { DetailList } from '@/features/booking/DetailList';
import { InviteFriendsButton } from '@/features/booking/InviteFriendsButton';

/* ───────────────────────────── Upcoming (S09) ───────────────────────────── */

export interface UpcomingBookingCardProps {
  booking: Booking;
  today: IsoDate | undefined;
  /** null while the server clock is unknown. */
  info: CancelInfo | null;
  serverNow: number | undefined;
  onCancel: (booking: Booking) => void;
}

/** "Today, 2:00 – 3:00 PM · Booked", court, "You + 2 others", cancellation line, actions. */
export function UpcomingBookingCard({
  booking,
  today,
  info,
  serverNow,
  onCancel,
}: UpcomingBookingCardProps) {
  const started = serverNow !== undefined && serverNow >= Date.parse(booking.start_time);
  const canInvite = spotsLeftOf(booking) > 0 && !started;
  const canCancel = info?.canCancel ?? false;

  let cancelLine: string | null = null;
  if (info) {
    if (!info.enabled) {
      cancelLine = "Cancelling yourself is turned off. If you can't come, tell the sports office.";
    } else if (info.canCancel && !info.graceOnly && info.cancelUntil !== null) {
      cancelLine = info.untilStart
        ? `Free cancellation any time before it starts at ${formatTime(info.cancelUntil)}`
        : `Free cancellation until ${formatTime(info.cancelUntil)}`;
    } else if (info.graceOnly) {
      cancelLine = `Booked by mistake? You can still undo it until ${formatTime(info.undoUntil)}`;
    } else if (started) {
      cancelLine = 'Your game has started.';
    } else if (info.cancelUntil !== null && !info.untilStart) {
      cancelLine = `Free cancellation ended at ${formatTime(info.cancelUntil)}. If you can't come, tell the sports office.`;
    }
  }

  return (
    <Card as="li" className="list-none">
      <div className="flex items-start justify-between gap-3">
        <h3 className="text-lg font-bold text-ink md:text-xl">
          {formatWhen(booking.start_time, booking.end_time, today)}
        </h3>
        <Tag tone="green" icon={Check}>
          Booked
        </Tag>
      </div>
      <DetailList
        className="mt-3"
        rows={[
          { icon: MapPin, label: 'Court', value: `${booking.sport_name} · ${booking.venue_name}` },
          {
            icon: Users,
            label: booking.capacity > 1 ? 'Players' : 'Court type',
            value: playersText(booking.booked_count, booking.capacity),
          },
        ]}
      />
      {cancelLine && (
        <p className="mt-3 flex items-start gap-2 text-[0.9375rem] text-slate">
          <Clock aria-hidden="true" size={18} strokeWidth={2} className="mt-0.5 shrink-0" />
          {cancelLine}
        </p>
      )}
      {(canInvite || canCancel) && (
        <div className={cn('mt-4 grid gap-3', canInvite && canCancel && 'min-[420px]:grid-cols-2')}>
          {canInvite && (
            <InviteFriendsButton
              sportId={booking.sport_id}
              venueId={booking.venue_id}
              start={booking.start_time}
              sportName={booking.sport_name}
              courtName={booking.venue_name}
            />
          )}
          {canCancel && (
            <Button variant="secondary" leadingIcon={X} onClick={() => onCancel(booking)}>
              Cancel spot
            </Button>
          )}
        </div>
      )}
    </Card>
  );
}

/* ───────────────────────────── Cancelled by the office ───────────────────────────── */

/** The office's reason in plain words (codes such as VERIFICATION_EXPIRED become a sentence). */
function OfficeReason({ reason }: { reason: string | null }) {
  const { text, quoted } = officeReasonForStudent(reason);
  return (
    <p className="mt-3 flex items-start gap-2.5 rounded-lg bg-danger-tint p-3 text-[0.9375rem] text-ink md:text-base">
      <MessageCircle
        aria-hidden="true"
        size={20}
        strokeWidth={2}
        className="mt-0.5 shrink-0 text-danger"
      />
      {quoted ? (
        <span>
          “{text}” <span className="whitespace-nowrap">— Sports office</span>
        </span>
      ) : (
        <span>{text}</span>
      )}
    </p>
  );
}

/** S09 office-cancelled card: tag, the office's reason quoted, "Book another time". */
export function OfficeCancelledCard({
  booking,
  today,
}: {
  booking: Booking;
  today: IsoDate | undefined;
}) {
  return (
    <Card as="li" className="list-none border-danger/30">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <h3 className="text-lg font-bold text-slate md:text-xl">
          {dayLabel(toIstDateString(booking.start_time), today)}, {formatTime(booking.start_time)}
        </h3>
        <Tag tone="danger" icon={Ban}>
          Cancelled by office
        </Tag>
      </div>
      <p className="mt-2 text-[0.9375rem] text-slate md:text-base">
        {booking.sport_name} · {booking.venue_name}
      </p>
      <OfficeReason reason={booking.cancellation_reason} />
      <Link
        to={`/book?sport=${booking.sport_id}`}
        className="mt-2 -ml-1 inline-flex min-h-11 items-center gap-1 rounded-lg px-1 font-bold text-au-red hover:underline"
      >
        Book another time
        <ChevronRight aria-hidden="true" size={20} strokeWidth={2} />
      </Link>
    </Card>
  );
}

/* ───────────────────────────── Past ───────────────────────────── */

const PAST_TAGS: Record<BookingStatus, { label: string; tone: TagTone; icon: typeof Check }> = {
  CONFIRMED: { label: 'Played', tone: 'green', icon: CircleCheck },
  NO_SHOW: { label: 'No-show', tone: 'amber', icon: UserX },
  CANCELLED_BY_USER: { label: 'Cancelled', tone: 'neutral', icon: Undo2 },
  CANCELLED_BY_ADMIN: { label: 'Cancelled by office', tone: 'danger', icon: Ban },
};

/** Past item: Played / No-show / Cancelled / Cancelled by office (+ the office's reason). */
export function PastBookingCard({
  booking,
  today,
}: {
  booking: Booking;
  today: IsoDate | undefined;
}) {
  const tag = PAST_TAGS[booking.status];
  return (
    <Card as="li" className="list-none">
      <div className="flex flex-wrap items-start justify-between gap-2">
        <h3 className="font-bold text-ink md:text-lg">
          {formatWhen(booking.start_time, booking.end_time, today)}
        </h3>
        <Tag tone={tag.tone} icon={tag.icon}>
          {tag.label}
        </Tag>
      </div>
      <p className="mt-1 text-[0.9375rem] text-slate">
        {booking.sport_name} · {booking.venue_name}
      </p>
      {booking.status === 'CANCELLED_BY_ADMIN' && (
        <OfficeReason reason={booking.cancellation_reason} />
      )}
      {booking.status === 'NO_SHOW' && (
        <p className="mt-2 text-[0.9375rem] text-charcoal">
          Staff marked you as not there. It still counted as one of that day&apos;s bookings.
        </p>
      )}
    </Card>
  );
}
