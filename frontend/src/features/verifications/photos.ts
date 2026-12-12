import { useEffect } from 'react';
import { idCardImageUrl } from '@/lib/api/endpoints';
import type { IdCardSide } from '@/lib/api/types';

/** What the approver sees when a photo can't be fetched. */
export const PHOTO_ERROR_TEXT = "Photo couldn't load. Try again.";

/**
 * The staff-only photo URL. Photos are `Cache-Control: no-store`; a retry adds a throwaway query
 * so the browser really asks again after a failed load.
 */
export function photoSrc(userId: string, side: IdCardSide, attempt: number): string {
  const url = idCardImageUrl(userId, side);
  return attempt === 0 ? url : `${url}${url.includes('?') ? '&' : '?'}retry=${attempt}`;
}

/** Fetch the next student's photos ahead of time (only the next one, never the whole queue). */
export function usePreloadPhotos(userId: string | null | undefined) {
  useEffect(() => {
    if (!userId) return;
    // Not cancelled on cleanup: when this student becomes the current one, the request in flight
    // is the one their photos are waiting for.
    for (const side of ['front', 'back'] as const) {
      new Image().src = idCardImageUrl(userId, side);
    }
  }, [userId]);
}
