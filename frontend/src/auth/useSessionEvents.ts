import { useQueryClient } from '@tanstack/react-query';
import { LogIn, ShieldAlert } from 'lucide-react';
import { useEffect, useRef } from 'react';
import { useLocation, useNavigate } from 'react-router';
import { useToast } from '@/components/ui/toast/useToast';
import { clearOnboardingDraft } from '@/features/onboarding/draft';
import { ACCESS_DENIED_EVENT, SESSION_EXPIRED_EVENT, type ApiError } from '@/lib/api/client';
import { messageForCode } from '@/lib/api/errors';
import { getMe } from '@/lib/api/endpoints';
import { queryKeys } from '@/lib/api/queryKeys';
import { isStaffRole } from '@/lib/api/types';
import { loginPathFor } from './next';
import { homePathFor } from './stage';

/** Failures that arrive together (ten polls at once) are handled once within this window. */
export const SESSION_EVENT_DEBOUNCE_MS = 3000;

/**
 * Reacts to the API client's events:
 * - 401 (`SESSION_EXPIRED_EVENT`): clear cached data, `me` = null, one toast, go to
 *   `/login?next=<current path and query>`.
 * - 403 FORBIDDEN / FORBIDDEN_ROLE (`ACCESS_DENIED_EVENT`): refetch `/me`, toast, go home.
 * - 403 ACCOUNT_UNVERIFIED for a student: refetch `/me`; the route guard moves them on.
 */
export function useSessionEvents(): void {
  const queryClient = useQueryClient();
  const navigate = useNavigate();
  const toast = useToast();
  const location = useLocation();
  const where = useRef(location);
  useEffect(() => {
    where.current = location;
  }, [location]);
  const lastHandled = useRef<Record<string, number>>({});

  useEffect(() => {
    function debounced(key: string): boolean {
      const now = Date.now();
      if (now - (lastHandled.current[key] ?? -Infinity) < SESSION_EVENT_DEBOUNCE_MS) return true;
      lastHandled.current[key] = now;
      return false;
    }

    function onSessionExpired() {
      // A shared device: the next person to sign in must not get this student's ID photos (#171).
      // Before the early returns, so every 401 clears it.
      clearOnboardingDraft();
      if (debounced('expired')) return;
      if (queryClient.getQueryData(queryKeys.me) === null) return; // already signed out
      queryClient.removeQueries({ predicate: (query) => query.queryKey[0] !== queryKeys.me[0] });
      queryClient.setQueryData(queryKeys.me, null);
      toast.show({ message: messageForCode('UNAUTHENTICATED'), icon: LogIn });
      const { pathname, search } = where.current;
      if (pathname !== '/login') {
        // The same URL the route guards use (loginPathFor), so the two redirects agree.
        void navigate(loginPathFor(pathname + search), { replace: true });
      }
    }

    async function onAccessDenied(event: Event) {
      const error = (event as CustomEvent<ApiError>).detail;
      if (debounced(`denied:${error.code}`)) return;
      let me;
      try {
        me = await queryClient.fetchQuery({
          queryKey: queryKeys.me,
          queryFn: () => getMe(),
          staleTime: 0,
        });
      } catch {
        return; // /me itself failed; the next poll or focus refetch will sort it out
      }
      if (!me) return; // signed out: the 401 handler takes over
      if (error.code === 'ACCOUNT_UNVERIFIED') return; // guards route students to /rejected or /reverify
      if (error.code === 'FORBIDDEN_ROLE' && !isStaffRole(me.role)) return;
      toast.show({
        message: messageForCode(error.code === 'FORBIDDEN' ? 'FORBIDDEN' : 'FORBIDDEN_ROLE'),
        icon: ShieldAlert,
      });
      void navigate(homePathFor(me), { replace: true });
    }

    function onDenied(event: Event) {
      void onAccessDenied(event);
    }

    window.addEventListener(SESSION_EXPIRED_EVENT, onSessionExpired);
    window.addEventListener(ACCESS_DENIED_EVENT, onDenied);
    return () => {
      window.removeEventListener(SESSION_EXPIRED_EVENT, onSessionExpired);
      window.removeEventListener(ACCESS_DENIED_EVENT, onDenied);
    };
  }, [queryClient, navigate, toast]);
}
