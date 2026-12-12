import { useEffect, useMemo, useState } from 'react';
import { Permission } from '@/auth/permissions';
import { useCan, useSession } from '@/auth/useSession';
import { useSettings, useStaffHomeSummary, useSports } from '@/lib/api/queries';
import type { Sport } from '@/lib/api/types';
import { toIstDateString } from '@/lib/time';
import type { BlockRules } from './blockModel';

const DEBOUNCE_MS = import.meta.env.MODE === 'test' ? 0 : 400;

/** `value` after it has stopped changing for a moment (compared by content). */
export function useDebouncedValue<T>(value: T, delay = DEBOUNCE_MS): T {
  const serialized = JSON.stringify(value);
  const [debounced, setDebounced] = useState<string>(serialized);
  useEffect(() => {
    const timer = setTimeout(() => setDebounced(serialized), delay);
    return () => clearTimeout(timer);
  }, [serialized, delay]);
  return JSON.parse(debounced) as T;
}

/** `max_block_series_days` default (business-rules.md), while the real value isn't known. */
const DEFAULT_SERIES_DAYS = 183;

/**
 * A usable series limit: a whole number of days, at least 1 (the database CHECK). Anything else
 * (missing, 0, negative, a fraction) counts as unknown, so the form never refuses every series.
 */
function seriesDays(value: unknown): number | undefined {
  return typeof value === 'number' && Number.isInteger(value) && value >= 1 ? value : undefined;
}

/** The server's "today" (from the polled Home summary), else the device's IST date. */
function serverToday(serverTime: string | undefined): string {
  return toIstDateString(serverTime ?? Date.now());
}

/**
 * Rules the block form needs, from Booking rules (Super admins) or `me.settings` (Reception
 * admins, who can't call `GET /admin/settings`), with the docs' defaults as a fallback.
 */
export function useBlockRules(): BlockRules & { serverTime: string | undefined } {
  const { me } = useSession();
  const canManageSetup = useCan(Permission.MANAGE_SETUP);
  const { data: settings } = useSettings({ enabled: canManageSetup });
  const { data: summary } = useStaffHomeSummary();
  return {
    today: serverToday(summary?.server_time),
    serverTime: summary?.server_time,
    maxSeriesDays:
      seriesDays(settings?.max_block_series_days) ??
      seriesDays(me?.settings.max_block_series_days) ??
      DEFAULT_SERIES_DAYS,
    granularity: settings?.block_granularity_mins ?? me?.settings.block_granularity_mins ?? 15,
    opening: settings?.opening_time ?? me?.settings.opening_time ?? '08:00',
    closing: settings?.closing_time ?? me?.settings.closing_time ?? '20:00',
  };
}

/** Active sports with their active courts, plus a venue-id → "Badminton · Court 1" lookup. */
export function useCourts() {
  const sports = useSports();
  // GET /sports lists active sports and courts only, so mark them active for the staff form.
  // TODO(#89): read GET /admin/sports instead.
  const list = useMemo<Sport[]>(
    () =>
      (sports.data ?? []).map((sport) => ({
        ...sport,
        is_active: true,
        venues: sport.venues.map((venue) => ({ ...venue, sport_id: sport.id, is_active: true })),
      })),
    [sports.data],
  );
  const names = new Map<number, string>();
  for (const sport of list) {
    for (const venue of sport.venues) names.set(venue.id, `${sport.name} · ${venue.name}`);
  }
  return {
    sports: list,
    isPending: sports.isPending,
    error: sports.error,
    venueName: (id: number) => names.get(id) ?? 'Court',
    venueShortName: (id: number) =>
      list.flatMap((s) => s.venues).find((v) => v.id === id)?.name ?? 'Court',
  };
}
