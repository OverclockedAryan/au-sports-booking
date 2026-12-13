import { CalendarDays, CalendarX2, CircleAlert, CircleCheck, Undo2, Users } from 'lucide-react';
import { useQueryClient } from '@tanstack/react-query';
import { useEffect, useRef, useState, type ReactNode } from 'react';
import { useNavigate, useSearchParams } from 'react-router';
import { STAGE_HOME, studentStage } from '@/auth/stage';
import { useSession } from '@/auth/useSession';
import {
  Banner,
  Button,
  ButtonLink,
  EmptyState,
  PageHeader,
  Skeleton,
  useToast,
} from '@/components/ui';
import {
  couldntRefresh,
  getErrorMessage,
  queryKeys,
  isApiError,
  useCancelBooking,
  useCreateBooking,
  useMyBookings,
  useQuota,
  useSlots,
  useRetryAfter,
  useSports,
} from '@/lib/api';
import type { BookableSport, Booking, CourtSlots, IsoDate, Slot } from '@/lib/api/types';
import { formatTime, toIstDateString } from '@/lib/time';
import { BookingRail } from './BookingRail';
import { BookingSuccess } from './BookingSuccess';
import {
  bookingErrorNotice,
  cancelErrorMessage,
  capacityHint,
  closedText,
  findSlot,
  formatLongDay,
  isBookable,
  LINK_GONE,
  linkNotice,
  parseDeepLink,
  parseSportParam,
  quotaFor,
  slotKey,
  undoWindowMs,
  whenPhrase,
  type Notice,
} from './bookingUtils';
import { ConfirmBookingSheet } from './ConfirmBookingSheet';
import { CourtCard } from './CourtCard';
import { CourtsTimesBoard } from './CourtsTimesBoard';
import { useIsDesktop, useServerNow } from './hooks';
import { NoticeBanner } from './NoticeBanner';
import { SlotsReadOnlyContext } from './slotsReadOnly';
import { QuotaCard } from './QuotaCard';
import { SportChips } from './SportChips';

const NO_SPORTS: BookableSport[] = [];

/**
 * S05–S08 (mobile) and SD01–SD02 (desktop) — Book a court.
 * Same-day grid for one sport, polled every 15 s. Tap an open time → confirm sheet → "You're in!"
 * with Invite friends and a 3-minute Undo toast. `409 SLOT_FULL` keeps the student on this screen
 * with a banner and a fresh grid. `/book?sport=&venue=&start=` (Invite friends) selects the sport,
 * highlights and focuses the slot, or says why it can't be booked. It never books automatically.
 * Students who aren't approved see the same grid read-only, with a banner to their status page.
 */
export default function BookPage() {
  const { me } = useSession();
  const settings = me?.settings;
  const stage = me ? studentStage(me) : 'approved';
  const readOnly = stage !== 'approved';
  const isDesktop = useIsDesktop();
  const navigate = useNavigate();
  const toast = useToast();
  const [searchParams, setSearchParams] = useSearchParams();
  const link = parseDeepLink(searchParams);

  const sportsQuery = useSports();
  const sports = sportsQuery.data ?? NO_SPORTS;
  const sport = sports.find((s) => s.id === parseSportParam(searchParams)) ?? sports[0];
  const sportId = sport?.id;

  // Day on screen: today, or the day of an Invite friends link (when the booking window allows).
  const [viewDate, setViewDate] = useState<IsoDate | undefined>(() => link?.date);
  const slotsQuery = useSlots(sportId, viewDate);
  const quotaQuery = useQuota(viewDate);
  const myBookingsQuery = useMyBookings();
  const grid = slotsQuery.data;
  const courts = grid?.venues ?? [];
  const serverNow = useServerNow(grid?.server_time, slotsQuery.dataUpdatedAt);
  const today = grid ? toIstDateString(grid.server_time) : undefined;
  const gridDate = grid?.date;
  const queryClient = useQueryClient();
  const shownDate = useRef(gridDate);
  useEffect(() => {
    // The grid moved to another day (a poll after IST midnight): quota and My bookings are not
    // polled, so fetch them again for the new day instead of showing yesterday's counts.
    if (gridDate && shownDate.current && shownDate.current !== gridDate) {
      void queryClient.invalidateQueries({ queryKey: queryKeys.quota.all });
      void queryClient.invalidateQueries({ queryKey: queryKeys.myBookings });
    }
    if (gridDate) shownDate.current = gridDate;
  }, [gridDate, queryClient]);
  // 404 from GET /slots: the sport was closed since GET /sports was cached. Fetch the sports again
  // so its chip goes and another sport is shown, instead of a stale grid that can't refresh.
  const sportGone = isApiError(slotsQuery.error, 'NOT_FOUND');
  useEffect(() => {
    if (sportGone) void queryClient.invalidateQueries({ queryKey: queryKeys.sports });
  }, [sportGone, queryClient]);
  const when = whenPhrase(gridDate, today);
  const quota = quotaFor(
    quotaQuery.data,
    sportId,
    courts.map((court) => court.venue_id),
  );

  const createBooking = useCreateBooking();
  const cancelBooking = useCancelBooking();
  // 429: "Book my spot" comes back after Retry-After seconds (default 5).
  const bookingCoolingDown = useRetryAfter(createBooking.error);
  const [selection, setSelection] = useState<{ venueId: number; start: string } | null>(null);
  const [notice, setNotice] = useState<Notice | null>(null);
  const [highlightKey, setHighlightKey] = useState<string | null>(null);
  const [expandedCourts, setExpandedCourts] = useState<ReadonlySet<number>>(() => new Set());
  const [boardEarlier, setBoardEarlier] = useState(false);
  const [success, setSuccess] = useState<Booking | null>(null);
  const [handledLink, setHandledLink] = useState<string | null>(null);

  /* Invite friends deep link: resolved once, as soon as the right grid is on screen. */
  if (link && handledLink !== link.key) {
    if (sportsQuery.isSuccess && !sports.some((s) => s.id === link.sportId)) {
      setHandledLink(link.key);
      setNotice({
        id: 'link-sport',
        source: 'link',
        tone: 'warn',
        title: "That sport isn't open for booking right now",
        text: 'Pick another sport below.',
      });
    } else if (viewDate && slotsQuery.isError && isApiError(slotsQuery.error, 'INVALID_WINDOW')) {
      setHandledLink(link.key);
      setViewDate(undefined);
      setNotice({ id: 'link-date', source: 'link', tone: 'info', title: LINK_GONE });
    } else if (grid && grid.sport_id === link.sportId && grid.date === link.date) {
      setHandledLink(link.key);
      const found = findSlot(grid, link.venueId, link.start);
      if (!found) {
        setNotice({
          id: `link-missing-${link.key}`,
          source: 'link',
          tone: 'info',
          title: LINK_GONE,
        });
      } else {
        setHighlightKey(slotKey(found.court.venue_id, found.slot.start));
        if (found.slot.state === 'past') {
          setExpandedCourts((current) => new Set(current).add(found.court.venue_id));
          setBoardEarlier(true);
        }
        const why = linkNotice(found.court, found.slot, quota);
        setNotice(why);
      }
    }
  }

  const selected = selection ? findSlot(grid, selection.venueId, selection.start) : null;
  const selectedKey = selected ? slotKey(selected.court.venue_id, selected.slot.start) : null;

  /** Drop `venue` / `start` once the link has done its job (keeps `?sport=`). */
  function clearLinkParams() {
    if (!searchParams.has('venue') && !searchParams.has('start')) return;
    setSearchParams(sportId ? { sport: String(sportId) } : {}, { replace: true });
  }

  function selectSport(id: number) {
    setSearchParams({ sport: String(id) }, { replace: true });
    setSelection(null);
    setNotice(null);
    setHighlightKey(null);
    setExpandedCourts(new Set());
    setBoardEarlier(false);
  }

  function pickSlot(court: CourtSlots, slot: Slot) {
    if (slot.state === 'mine') {
      void navigate('/my-bookings');
      return;
    }
    if (readOnly || !isBookable(slot.state) || grid?.sport_id !== sportId) return;
    createBooking.reset();
    setSelection({ venueId: court.venue_id, start: slot.start });
    setNotice(null);
    setHighlightKey(null);
    clearLinkParams();
  }

  function closeSheet() {
    setSelection(null);
    createBooking.reset();
    clearLinkParams();
  }

  async function undo(booking: Booking) {
    try {
      await cancelBooking.mutateAsync({ bookingId: booking.id });
      toast.show({ message: 'Booking undone. Your spot is free again.', icon: Undo2 });
      setSuccess((current) => (current?.id === booking.id ? null : current));
    } catch (error) {
      toast.show({ message: cancelErrorMessage(error), icon: CircleAlert, tone: 'danger' });
    }
  }

  function showUndoToast(booking: Booking) {
    const ms = undoWindowMs(booking);
    if (!settings?.enable_self_cancellation || ms <= 0) return;
    toast.show({
      id: 'booking-undo',
      message: `Booked. Undo within ${Math.max(1, Math.round(ms / 60_000))} min`,
      icon: CircleCheck,
      duration: ms,
      action: { label: 'Undo', onClick: () => void undo(booking) },
    });
  }

  function confirmBooking() {
    if (!selected) return;
    const { court, slot } = selected;
    createBooking.mutate(
      { venue_id: court.venue_id, start_time: slot.start, end_time: slot.end },
      {
        onSuccess: (booking) => {
          setSelection(null);
          setNotice(null);
          setHighlightKey(null);
          setSuccess(booking);
          clearLinkParams();
          showUndoToast(booking);
        },
        onError: (error) => {
          // SLOT_FULL & co.: close, explain above the grid, stay here (the grid is refetched by
          // useCreateBooking). Other errors stay in the sheet so the student can retry.
          const why = bookingErrorNotice(error, court, slot);
          if (!why) return;
          setSelection(null);
          setNotice(why);
          clearLinkParams();
        },
      },
    );
  }

  if (success) {
    return <BookingSuccess booking={success} today={today} onDone={() => setSuccess(null)} />;
  }

  /* ── Page ─────────────────────────────────────────────────────────────── */

  const eyebrow = gridDate ? (
    <>
      <CalendarDays aria-hidden="true" size={18} strokeWidth={2} />
      <span>
        {gridDate === today ? `Today · ${formatLongDay(gridDate)}` : formatLongDay(gridDate)}
      </span>
      {gridDate !== today && (
        <button
          type="button"
          onClick={() => setViewDate(undefined)}
          className="ml-1 min-h-11 rounded-lg px-1 font-semibold text-au-red underline"
        >
          Show today
        </button>
      )}
    </>
  ) : (
    <Skeleton className="h-4 w-56" />
  );

  let body: ReactNode;
  if (sportsQuery.isPending) {
    body = <GridSkeleton />;
  } else if (sportsQuery.isError) {
    body = (
      <Banner
        tone="danger"
        title="We couldn't load the sports."
        text={getErrorMessage(sportsQuery.error)}
        action={
          <Button size="sm" variant="secondary" onClick={() => void sportsQuery.refetch()}>
            Try again
          </Button>
        }
      />
    );
  } else if (!sport) {
    body = (
      <EmptyState
        icon={CalendarX2}
        title="No courts are open for booking today."
        text="Please check again later."
      />
    );
  } else if (!grid && slotsQuery.isError) {
    body = (
      <Banner
        tone="danger"
        title="We couldn't load the times."
        text={getErrorMessage(slotsQuery.error)}
        action={
          <Button size="sm" variant="secondary" onClick={() => void slotsQuery.refetch()}>
            Try again
          </Button>
        }
      />
    );
  } else if (!grid) {
    body = <GridSkeleton />;
  } else if (courts.length === 0) {
    body = (
      <EmptyState
        icon={CalendarX2}
        title="No courts are open for booking today."
        text="Try another sport, or check again later."
      />
    );
  } else if (isDesktop) {
    body = (
      <CourtsTimesBoard
        courts={courts}
        sportName={sport.name}
        showEarlier={boardEarlier}
        onToggleEarlier={() => setBoardEarlier((value) => !value)}
        selectedKey={selectedKey}
        highlightKey={highlightKey}
        onPick={pickSlot}
      />
    );
  } else {
    body = (
      <div className="flex flex-col gap-4">
        {courts.map((court) => (
          <CourtCard
            key={court.venue_id}
            court={court}
            showEarlier={expandedCourts.has(court.venue_id)}
            onToggleEarlier={() =>
              setExpandedCourts((current) => {
                const next = new Set(current);
                if (!next.delete(court.venue_id)) next.add(court.venue_id);
                return next;
              })
            }
            selectedKey={selectedKey}
            highlightKey={highlightKey}
            onPick={pickSlot}
          />
        ))}
      </div>
    );
  }

  const controls = (
    <>
      <SportChips
        sports={sports}
        selectedId={sportId}
        onSelect={selectSport}
        loading={sportsQuery.isPending}
      />
      {readOnly && (
        <Banner
          tone="info"
          className="mb-4"
          title={
            stage === 'pending'
              ? "Your ID check isn't finished yet"
              : "You can't book until your ID check is sorted"
          }
          text="You can look at the times, but booking opens once your ID is approved."
          action={
            <ButtonLink to={STAGE_HOME[stage]} size="sm" variant="secondary">
              See my status
            </ButtonLink>
          }
        />
      )}
      {notice && (
        <NoticeBanner
          key={notice.id}
          notice={notice}
          text={closedText(notice, grid)}
          onDismiss={() => {
            setNotice(null);
            clearLinkParams();
          }}
        />
      )}
      {courts.length > 0 && (
        <p className="mb-4 flex items-start gap-2 text-[0.9375rem] text-slate">
          <Users aria-hidden="true" size={20} strokeWidth={2} className="mt-px shrink-0" />
          {capacityHint(courts, isDesktop)}
        </p>
      )}
      {couldntRefresh(slotsQuery) && grid && (
        <div
          role="status"
          className="mb-3 flex flex-wrap items-center gap-x-3 text-[0.9375rem] text-amber"
        >
          <span>Couldn&apos;t refresh — showing times from {formatTime(grid.server_time)}</span>
          <Button size="sm" variant="secondary" onClick={() => void slotsQuery.refetch()}>
            Try again
          </Button>
        </div>
      )}
      {body}
    </>
  );

  const todaysBookings =
    myBookingsQuery.data?.upcoming.filter((booking) => booking.booking_date === gridDate) ?? [];

  const unavailableText =
    selected && !isBookable(selected.slot.state)
      ? selected.slot.state === 'full'
        ? 'That time just became full. Pick another time.'
        : "This time can't be booked any more. Pick another time."
      : undefined;

  return (
    <SlotsReadOnlyContext.Provider value={readOnly}>
      <div aria-busy={slotsQuery.isPlaceholderData || undefined}>
        <PageHeader
          eyebrow={eyebrow}
          title="Book a court"
          actions={
            isDesktop ? (
              <QuotaCard compact summary={quota} when={when} loading={quotaQuery.isPending} />
            ) : undefined
          }
        />
        {!isDesktop && (
          <QuotaCard
            summary={quota}
            when={when}
            loading={quotaQuery.isPending}
            settings={settings}
          />
        )}

        {isDesktop ? (
          <div className="grid grid-cols-[minmax(0,1fr)_22rem] items-start gap-6">
            <div className="min-w-0">{controls}</div>
            {settings && (
              <BookingRail
                bookings={todaysBookings}
                loading={myBookingsQuery.isPending}
                settings={settings}
                serverNow={serverNow}
                quota={quota}
                sharedSpots={courts.some((court) => court.capacity > 1)}
              />
            )}
          </div>
        ) : (
          controls
        )}

        {selected && settings && serverNow !== undefined && sport && (
          <ConfirmBookingSheet
            court={selected.court}
            slot={selected.slot}
            sportName={sport.name}
            today={today}
            when={when}
            settings={settings}
            serverNow={serverNow}
            quota={quota}
            submitting={createBooking.isPending}
            error={createBooking.error}
            unavailableText={unavailableText}
            coolingDown={bookingCoolingDown}
            onConfirm={confirmBooking}
            onClose={closeSheet}
          />
        )}
      </div>
    </SlotsReadOnlyContext.Provider>
  );
}

function GridSkeleton() {
  return (
    <div className="flex flex-col gap-4" aria-busy="true">
      <span className="sr-only" role="status">
        Loading times
      </span>
      {[0, 1].map((index) => (
        <div key={index} className="rounded-xl border border-line bg-white p-4">
          <Skeleton className="mb-4 h-6 w-32" />
          <div className="grid grid-cols-3 gap-2">
            {[0, 1, 2, 3, 4, 5].map((cell) => (
              <Skeleton key={cell} className="h-14 rounded-lg" />
            ))}
          </div>
        </div>
      ))}
    </div>
  );
}
