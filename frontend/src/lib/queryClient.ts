import { QueryClient } from '@tanstack/react-query';
import { ApiError } from '@/lib/api/client';

/** Retry network/5xx errors once; never retry 4xx (they won't change on their own). */
function shouldRetry(failureCount: number, error: unknown): boolean {
  if (error instanceof ApiError && error.status >= 400 && error.status < 500) return false;
  return failureCount < 1;
}

export function createQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: {
      queries: {
        retry: shouldRetry,
        staleTime: 15_000,
        refetchOnWindowFocus: true,
        // Polling pauses in hidden tabs and refetches on focus. A failed poll keeps the last good
        // data (TanStack default); pages read `couldntRefresh(query)` to show a notice.
        refetchIntervalInBackground: false,
      },
      mutations: {
        retry: false,
      },
    },
  });
}
