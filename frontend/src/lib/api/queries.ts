/**
 * Core TanStack Query hooks shared across features.
 * Feature-specific hooks live in their feature folder (e.g. `features/today/queries.ts`)
 * and should reuse `queryKeys` + the endpoint functions.
 */
import {
  queryOptions,
  useMutation,
  useQuery,
  keepPreviousData,
  useQueryClient,
  type QueryClient,
} from '@tanstack/react-query';
import { POLL_SLOTS_MS, POLL_STAFF_SUMMARY_MS } from '@/lib/constants';
import {
  cancelBooking,
  createBooking,
  getAdminSettings,
  getMe,
  getMyBookings,
  getPrograms,
  getQuota,
  getSlots,
  getSports,
  getStaffHome,
} from './endpoints';
import { isApiError } from './client';
import { queryKeys } from './queryKeys';
import type {
  BookableSport,
  BookableVenue,
  CancelBookingInput,
  CreateBookingInput,
  IsoDate,
} from './types';

/**
 * True when a background refresh failed but the last good data is still shown: pages show a
 * "Couldn't refresh" notice next to it instead of an error screen.
 */
export function couldntRefresh(query: { isRefetchError: boolean }): boolean {
  return query.isRefetchError;
}

/* ───────────────────────────── Session ───────────────────────────── */

export const meQueryOptions = () =>
  queryOptions({
    queryKey: queryKeys.me,
    queryFn: ({ signal }) => getMe({ signal }),
    staleTime: 60_000,
  });

/** The signed-in user, or `null` when signed out. Prefer `useSession()` in components. */
export function useMe() {
  return useQuery(meQueryOptions());
}

/* ───────────────────────────── Reference data ───────────────────────────── */

const sportsQueryOptions = () =>
  queryOptions({
    queryKey: queryKeys.sports,
    queryFn: ({ signal }) => getSports({ signal }),
    staleTime: 5 * 60_000,
  });

/** Active sports, each with its active venues. */
export function useSports() {
  return useQuery(sportsQueryOptions());
}

/** Active venues (courts/tables), optionally for one sport. Derived from `GET /sports`. */
export function useVenues(sportId?: number) {
  return useQuery({
    ...sportsQueryOptions(),
    select: (sports: BookableSport[]): BookableVenue[] =>
      sportId === undefined
        ? sports.flatMap((sport) => sport.venues)
        : (sports.find((sport) => sport.id === sportId)?.venues ?? []),
  });
}

/** Active programmes (onboarding dropdown). */
export function usePrograms() {
  return useQuery({
    queryKey: queryKeys.programs,
    queryFn: ({ signal }) => getPrograms({ signal }),
    staleTime: 10 * 60_000,
  });
}

/* ───────────────────────────── Booking ───────────────────────────── */

/** Slot grid for one sport and day; polls every 15 s (ADR-007). Disabled until a sport is picked. */
export function useSlots(sportId: number | undefined, date?: IsoDate) {
  return useQuery({
    queryKey: queryKeys.slots.grid(sportId, date),
    queryFn: ({ signal }) => getSlots(sportId!, date, { signal }),
    enabled: sportId !== undefined,
    // Switching sport keeps the old grid on screen until the new one arrives.
    placeholderData: keepPreviousData,
    refetchInterval: POLL_SLOTS_MS,
    staleTime: 5_000,
  });
}

/** Today's (or `date`'s) quota usage for the signed-in student. */
export function useQuota(date?: IsoDate) {
  return useQuery({
    queryKey: queryKeys.quota.byDate(date),
    queryFn: ({ signal }) => getQuota(date, { signal }),
    staleTime: 10_000,
  });
}

/** Upcoming and past bookings for the signed-in student. */
export function useMyBookings() {
  return useQuery({
    queryKey: queryKeys.myBookings,
    queryFn: ({ signal }) => getMyBookings({ signal }),
    staleTime: 10_000,
  });
}

/** Everything a booking or cancellation changes: slot grids, quota, My bookings. */
export function invalidateBookingData(queryClient: QueryClient) {
  return Promise.all([
    queryClient.invalidateQueries({ queryKey: queryKeys.slots.all }),
    queryClient.invalidateQueries({ queryKey: queryKeys.quota.all }),
    queryClient.invalidateQueries({ queryKey: queryKeys.myBookings }),
  ]);
}

/**
 * Errors that mean the student's account or the office's settings changed: refetch `/me` so the
 * route guard moves them to their status page (`ACCOUNT_UNVERIFIED`) or Cancel disappears
 * (`FEATURE_DISABLED`).
 */
function refreshSessionOnError(queryClient: QueryClient, error: unknown) {
  if (isApiError(error, 'ACCOUNT_UNVERIFIED') || isApiError(error, 'FEATURE_DISABLED')) {
    void queryClient.invalidateQueries({ queryKey: queryKeys.me });
  }
}

/**
 * Book one spot. Always refreshes slots/quota/my bookings afterwards — including on
 * `409 SLOT_FULL`, so the grid shows the slot as Full while the student stays on the screen.
 */
export function useCreateBooking() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (input: CreateBookingInput) => createBooking(input),
    onError: (error) => refreshSessionOnError(queryClient, error),
    onSettled: () => invalidateBookingData(queryClient),
  });
}

/** Self-cancel (also used by the 3-minute "Undo" toast after booking). */
export function useCancelBooking() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: ({ bookingId, ...input }: CancelBookingInput & { bookingId: string }) =>
      cancelBooking(bookingId, input),
    onError: (error) => refreshSessionOnError(queryClient, error),
    onSettled: () => invalidateBookingData(queryClient),
  });
}

/* ───────────────────────────── Staff ───────────────────────────── */

/** Full system settings (`GET /admin/settings`). Students read `me.settings` instead. */
export function useSettings(options: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: queryKeys.admin.settings,
    queryFn: ({ signal }) => getAdminSettings({ signal }),
    staleTime: 60_000,
    enabled: options.enabled ?? true,
  });
}

/** Staff Home summary; also feeds the "ID checks" badge in the staff navigation. */
export function useStaffHomeSummary(options: { enabled?: boolean } = {}) {
  return useQuery({
    queryKey: queryKeys.admin.home,
    queryFn: ({ signal }) => getStaffHome({ signal }),
    refetchInterval: POLL_STAFF_SUMMARY_MS,
    staleTime: 10_000,
    enabled: options.enabled ?? true,
  });
}
