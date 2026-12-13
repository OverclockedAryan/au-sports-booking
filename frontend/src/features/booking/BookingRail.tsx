import { CalendarCheck, Check, MapPin, Timer, Undo2, X, type LucideIcon } from 'lucide-react';
import { useState } from 'react';
import { Button, Card, Skeleton, SlotButton } from '@/components/ui';
import type { Booking, PublicSettings, SlotState } from '@/lib/api/types';
import { SELF_CANCEL_GRACE_MINS } from '@/lib/constants';
import { CancelSpotSheet } from '@/features/my-bookings/CancelSpotSheet';
import {
  cancelInfo,
  dailyLimitRule,
  formatSlotRange,
  playersText,
  spotsLeftOf,
  type QuotaSummary,
} from './bookingUtils';
import { InviteFriendsButton } from './InviteFriendsButton';

export interface BookingRailProps {
  /** The student's CONFIRMED bookings for the day on screen. */
  bookings: Booking[];
  loading: boolean;
  settings: PublicSettings;
  serverNow: number | undefined;
  quota: QuotaSummary | null;
  /**
   * True when a court on the board has shared spots (capacity > 1). Every real court is a whole
   * court (decision #61), so the key explains Available / Booked unless shared courts are shown.
   */
  sharedSpots: boolean;
}

/** Desktop right rail (SD01): your bookings today, what the times mean, good to know. */
export function BookingRail({
  bookings,
  loading,
  settings,
  serverNow,
  quota,
  sharedSpots,
}: BookingRailProps) {
  return (
    <aside aria-label="Your day and the rules" className="flex flex-col gap-4">
      <TodayBookings
        bookings={bookings}
        loading={loading}
        settings={settings}
        serverNow={serverNow}
      />
      <SlotKey sharedSpots={sharedSpots} />
      <GoodToKnow settings={settings} quota={quota} />
    </aside>
  );
}

function TodayBookings({
  bookings,
  loading,
  settings,
  serverNow,
}: Omit<BookingRailProps, 'quota' | 'sharedSpots'>) {
  const [cancelling, setCancelling] = useState<Booking | null>(null);
  return (
    <Card as="section" aria-labelledby="rail-today" padding="sm" className="p-4">
      <h2 id="rail-today" className="mb-3 text-lg font-bold text-ink">
        Your bookings today
      </h2>
      {loading ? (
        <Skeleton lines={2} />
      ) : bookings.length === 0 ? (
        <p className="text-[0.9375rem] text-slate">
          Nothing booked yet. Pick a time on the board to book a spot.
        </p>
      ) : (
        <ul className="flex flex-col gap-4">
          {bookings.map((booking) => {
            const info = serverNow === undefined ? null : cancelInfo(booking, settings, serverNow);
            const ended = serverNow !== undefined && serverNow >= Date.parse(booking.end_time);
            const canInvite = spotsLeftOf(booking) > 0 && !ended;
            return (
              <li key={booking.id}>
                <div className="flex items-center gap-3 rounded-lg bg-au-red-tint p-3">
                  <span className="flex size-9 shrink-0 items-center justify-center rounded-full bg-au-red text-white">
                    <Check aria-hidden="true" size={20} strokeWidth={2.5} />
                  </span>
                  <div className="min-w-0">
                    <p className="font-bold text-ink">
                      {formatSlotRange(booking.start_time, booking.end_time)} · {booking.venue_name}
                    </p>
                    <p className="text-sm text-slate">
                      {booking.sport_name} ·{' '}
                      {playersText(booking.booked_count, booking.capacity, { withSpotsLeft: true })}
                    </p>
                  </div>
                </div>
                {(canInvite || info?.canCancel) && (
                  <div className="mt-2 grid grid-cols-2 gap-2">
                    {canInvite && (
                      <InviteFriendsButton
                        size="sm"
                        sportId={booking.sport_id}
                        venueId={booking.venue_id}
                        start={booking.start_time}
                        sportName={booking.sport_name}
                        courtName={booking.venue_name}
                        className={info?.canCancel ? undefined : 'col-span-2'}
                      />
                    )}
                    {info?.canCancel && (
                      <Button
                        size="sm"
                        variant="secondary"
                        leadingIcon={X}
                        onClick={() => setCancelling(booking)}
                        className={canInvite ? undefined : 'col-span-2'}
                      >
                        Cancel
                      </Button>
                    )}
                  </div>
                )}
              </li>
            );
          })}
        </ul>
      )}
      <CancelSpotSheet booking={cancelling} onClose={() => setCancelling(null)} />
    </Card>
  );
}

interface KeyItem {
  label: string;
  state: SlotState;
  spotsLeft: number;
  blockReason?: string;
  meaning: string;
}

/** The same picture key for every court: Closed and Limit look alike on whole and shared courts. */
const COMMON_KEY_ITEMS: KeyItem[] = [
  {
    label: 'Closed',
    state: 'blocked',
    spotsLeft: 0,
    blockReason: 'Reason',
    meaning: 'The sports office closed the court. The reason is shown.',
  },
  {
    label: 'Limit',
    state: 'limit',
    spotsLeft: 0,
    meaning: "You've used your bookings for today.",
  },
];

/** Whole courts (capacity 1): every real court for now (decision #61). */
const WHOLE_COURT_KEY: { capacity: number; items: KeyItem[] } = {
  capacity: 1,
  items: [
    {
      label: 'Available',
      state: 'open',
      spotsLeft: 1,
      meaning: 'Nobody has booked the court yet.',
    },
    { label: 'Booked', state: 'full', spotsLeft: 0, meaning: 'Someone has booked the court.' },
    { label: 'Yours', state: 'mine', spotsLeft: 0, meaning: "You're in: you booked the court." },
    ...COMMON_KEY_ITEMS,
  ],
};

/** Shared spots (capacity > 1), shown only when a court on the board has them. */
const SHARED_SPOTS_KEY: { capacity: number; items: KeyItem[] } = {
  capacity: 4,
  items: [
    {
      label: '2 left',
      state: 'open',
      spotsLeft: 2,
      meaning: 'Spots are free. Filled dots show how many players have booked.',
    },
    { label: 'Last spot', state: 'last', spotsLeft: 1, meaning: 'Only 1 spot is left.' },
    { label: 'Full', state: 'full', spotsLeft: 0, meaning: 'Every spot is booked.' },
    { label: 'Yours', state: 'mine', spotsLeft: 1, meaning: "You're in: you have a spot." },
    ...COMMON_KEY_ITEMS,
  ],
};

/** "What the times mean" — real SlotButtons as a picture key, plus the meaning in words. */
function SlotKey({ sharedSpots }: { sharedSpots: boolean }) {
  const key = sharedSpots ? SHARED_SPOTS_KEY : WHOLE_COURT_KEY;
  return (
    <Card as="section" aria-labelledby="rail-key" padding="sm" className="p-4">
      <h2 id="rail-key" className="mb-3 text-lg font-bold text-ink">
        What the times mean
      </h2>
      <ul className="grid grid-cols-2 gap-2">
        {key.items.map((item) => (
          <li key={item.label}>
            <div inert aria-hidden="true" className="pointer-events-none">
              <SlotButton
                state={item.state}
                time={item.label}
                capacity={key.capacity}
                spotsLeft={item.spotsLeft}
                blockReason={item.blockReason}
                tabIndex={-1}
              />
            </div>
            <span className="sr-only">
              {item.label}: {item.meaning}
            </span>
          </li>
        ))}
      </ul>
    </Card>
  );
}

function GoodToKnow({ settings, quota }: { settings: PublicSettings; quota: QuotaSummary | null }) {
  const rules: Array<{ icon: LucideIcon; text: string }> = [];
  if (quota) rules.push({ icon: CalendarCheck, text: dailyLimitRule(quota) });
  rules.push({
    icon: Undo2,
    text: !settings.enable_self_cancellation
      ? 'Cancelling yourself is turned off right now'
      : settings.self_cancel_cutoff_mins === 0
        ? 'Cancel free any time before the start'
        : `Cancel free up to ${settings.self_cancel_cutoff_mins} min before the start`,
  });
  if (settings.enable_self_cancellation) {
    rules.push({
      icon: Undo2,
      text: `Booked by mistake? Undo within ${SELF_CANCEL_GRACE_MINS} min, even once it's started`,
    });
  }
  rules.push({
    icon: Timer,
    text: `Arrive within ${settings.no_show_after_mins} min of the start`,
  });
  if (settings.max_courts_per_day) {
    rules.push({
      icon: MapPin,
      text: `Up to ${settings.max_courts_per_day} different courts a day`,
    });
  }
  return (
    <Card as="section" aria-labelledby="rail-rules" padding="sm" className="p-4">
      <h2 id="rail-rules" className="mb-3 text-lg font-bold text-ink">
        Good to know
      </h2>
      <ul className="flex flex-col gap-2.5 text-[0.9375rem] text-charcoal">
        {rules.map(({ icon: Icon, text }) => (
          <li key={text} className="flex items-start gap-2.5">
            <Icon
              aria-hidden="true"
              size={18}
              strokeWidth={2}
              className="mt-0.5 shrink-0 text-slate"
            />
            {text}
          </li>
        ))}
      </ul>
    </Card>
  );
}
