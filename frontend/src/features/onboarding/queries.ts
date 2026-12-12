import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query';
import { CircleCheck } from 'lucide-react';
import { useEffect } from 'react';
import { useToast } from '@/components/ui/toast/useToast';
import { submitOnboarding } from '@/lib/api/endpoints';
import { meQueryOptions } from '@/lib/api/queries';
import { queryKeys } from '@/lib/api/queryKeys';
import type { Me, OnboardingInput } from '@/lib/api/types';

/** How often the waiting page re-checks `GET /me` so it moves on by itself once approved. */
export const PENDING_RECHECK_MS = 30_000;

/**
 * `POST /me/onboarding`. On success the session's `me` is replaced with the response (the student
 * is now PENDING), so every guard sees the new stage straight away.
 */
export function useSubmitOnboarding() {
  const queryClient = useQueryClient();
  return useMutation({
    mutationFn: (input: OnboardingInput) => submitOnboarding(input),
    onSuccess: async (me: Me | undefined) => {
      // TODO(contract): response body not in api-design.md; we assume the updated `Me` and fall
      // back to re-fetching `GET /me` if the server sends something else.
      if (me && typeof me === 'object' && 'verification_status' in me) {
        queryClient.setQueryData(queryKeys.me, me);
      } else {
        await queryClient.fetchQuery({ ...meQueryOptions(), staleTime: 0 });
      }
    },
  });
}

/**
 * Re-checks `GET /me` on the waiting page every 30 s and when the tab regains focus (shares the
 * session's cache entry; `staleTime: 0` so a focus always refetches). When the status turns
 * APPROVED it shows the toast; the route guard then moves the student to `/book`.
 */
export function useMeRecheck(intervalMs = PENDING_RECHECK_MS) {
  const queryClient = useQueryClient();
  const toast = useToast();
  useEffect(() => {
    let announced = false;
    // Listen to the cache: the guard unmounts this page in the same render that sees APPROVED.
    return queryClient.getQueryCache().subscribe((event) => {
      if (event.type !== 'updated' || event.action.type !== 'success') return;
      if ((event.query.queryKey as readonly unknown[])[0] !== queryKeys.me[0]) return;
      const me = event.query.state.data as Me | null | undefined;
      if (me?.verification_status === 'APPROVED' && !announced) {
        announced = true;
        toast.show({
          message: "You're approved — you can book now.",
          tone: 'success',
          icon: CircleCheck,
        });
      }
    });
  }, [queryClient, toast]);
  return useQuery({
    ...meQueryOptions(),
    staleTime: 0,
    refetchInterval: intervalMs,
    refetchOnWindowFocus: true,
  });
}
