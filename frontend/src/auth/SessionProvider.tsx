import { useQueryClient } from '@tanstack/react-query';
import { LogIn } from 'lucide-react';
import { useCallback, useEffect, useMemo, type ReactNode } from 'react';
import { useNavigate } from 'react-router';
import { useToast } from '@/components/ui/toast/useToast';
import { clearOnboardingDraft } from '@/features/onboarding/draft';
import { SESSION_EXPIRED_EVENT } from '@/lib/api/client';
import { logout } from '@/lib/api/endpoints';
import { useMe } from '@/lib/api/queries';
import { queryKeys } from '@/lib/api/queryKeys';
import { isStaffRole } from '@/lib/api/types';
import { SessionContext, type Session } from './sessionContext';

/**
 * Loads `GET /me` and exposes the session. Mounted inside the router (root route) so it can
 * navigate. On any 401 from another request the cache is cleared and the user lands on /login.
 */
export function SessionProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const toast = useToast();
  const meQuery = useMe();

  useEffect(() => {
    function onSessionExpired() {
      // A shared device: the next person to sign in must not get this student's ID photos.
      clearOnboardingDraft();
      queryClient.removeQueries({ predicate: (query) => query.queryKey[0] !== queryKeys.me[0] });
      queryClient.setQueryData(queryKeys.me, null);
      toast.show({ message: 'Your session has ended. Please sign in again.', icon: LogIn });
    }
    window.addEventListener(SESSION_EXPIRED_EVENT, onSessionExpired);
    return () => window.removeEventListener(SESSION_EXPIRED_EVENT, onSessionExpired);
  }, [queryClient, toast]);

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
