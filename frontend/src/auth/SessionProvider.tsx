import { useQueryClient } from '@tanstack/react-query';
import { useCallback, useMemo, type ReactNode } from 'react';
import { useNavigate } from 'react-router';
import { clearOnboardingDraft } from '@/features/onboarding/draft';
import { logout } from '@/lib/api/endpoints';
import { useMe } from '@/lib/api/queries';
import { queryKeys } from '@/lib/api/queryKeys';
import { isStaffRole } from '@/lib/api/types';
import { SessionContext, type Session } from './sessionContext';
import { useSessionEvents } from './useSessionEvents';

/**
 * Loads `GET /me` and exposes the session. Mounted inside the router (root route) so it can
 * navigate. See `useSessionEvents` for 401/403 handling.
 */
export function SessionProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const meQuery = useMe();

  useSessionEvents();

  const signOut = useCallback(async () => {
    try {
      await logout();
    } catch {
      // Even if the request fails, drop local state so the user is signed out here.
    }
    queryClient.clear();
    queryClient.setQueryData(queryKeys.me, null);
    clearOnboardingDraft();
    await navigate('/login', { replace: true });
  }, [navigate, queryClient]);

  const { data, status: queryStatus, error, refetch } = meQuery;

  const refresh = useCallback(async () => {
    await refetch();
  }, [refetch]);

  const session = useMemo<Session>(() => {
    const me = data ?? null;
    let status: Session['status'];
    if (queryStatus === 'pending') status = 'loading';
    else if (queryStatus === 'error' && data === undefined) status = 'error';
    else status = me ? 'authenticated' : 'unauthenticated';
    return {
      status,
      me,
      role: me?.role ?? null,
      isStaff: isStaffRole(me?.role),
      error: status === 'error' ? error : null,
      signOut,
      refresh,
    };
  }, [data, queryStatus, error, signOut, refresh]);

  return <SessionContext value={session}>{children}</SessionContext>;
}
