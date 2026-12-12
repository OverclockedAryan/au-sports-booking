import { Navigate, Outlet, useLocation } from 'react-router';
import { FullPageError } from '@/components/FullPageError';
import { NoAccess } from '@/components/NoAccess';
import { FullPageSpinner } from '@/components/ui';
import { isStaffRole } from '@/lib/api/types';
import { can, type Permission } from './permissions';
import { homePathFor, STAGE_HOME, studentStage, type StudentStage } from './stage';
import { useSession } from './useSession';

/** Shared handling of the loading / error / signed-out states. Returns null when signed in. */
function useSessionGate() {
  const session = useSession();
  const location = useLocation();
  if (session.status === 'loading')
    return { element: <FullPageSpinner label="Loading your account" /> };
  if (session.status === 'error') {
    return {
      element: <FullPageError error={session.error} onRetry={() => void session.refresh()} />,
    };
  }
  if (!session.me) {
    // Same URL as the session-expired redirect (useSessionEvents): when a 401 clears `me`, both
    // navigate at once, and whichever lands last must keep `next`.
    const from = location.pathname + location.search;
    return {
      element: <Navigate to={`/login?next=${encodeURIComponent(from)}`} replace state={{ from }} />,
    };
  }
  return { me: session.me };
}

export interface RequireStudentProps {
  /**
   * Student stages allowed on this route (default: approved only). Any other stage is sent to
   * its own page: not onboarded → /onboarding/details, PENDING → /pending, rejected → /rejected,
   * EXPIRED → /reverify, approved → /book. Staff are sent to /admin.
   */
  allow?: readonly StudentStage[];
}

export function RequireStudent({ allow = ['approved'] }: RequireStudentProps) {
  const gate = useSessionGate();
  if (!gate.me) return gate.element;
  if (isStaffRole(gate.me.role)) return <Navigate to="/admin" replace />;
  const stage = studentStage(gate.me);
  if (!allow.includes(stage)) return <Navigate to={STAGE_HOME[stage]} replace />;
  return <Outlet />;
}

export interface RequireStaffProps {
  /**
   * When given, staff without it see "You don't have access to this page" with a link to Home
   * (permissions.md §6). Students opening any /admin URL are sent to their own home (/book).
   */
  permission?: Permission;
}

export function RequireStaff({ permission }: RequireStaffProps) {
  const gate = useSessionGate();
  if (!gate.me) return gate.element;
  const { me } = gate;
  if (!isStaffRole(me.role)) return <Navigate to={homePathFor(me)} replace />;
  if (permission && !can(me, permission)) return <NoAccess />;
  return <Outlet />;
}

/** The in-app path a guard sent to /login (`state.from`), e.g. an "Invite friends" link. */
function returnPathFrom(state: unknown): string | null {
  const from = (state as { from?: unknown } | null)?.from;
  return typeof from === 'string' && from.startsWith('/') && !from.startsWith('//') ? from : null;
}

/**
 * For /login: signed-in users go back to the page that sent them here (pages.md: "a signed-out
 * friend signs in first and comes back to the same link"), else straight to their home page.
 * The usual guards still apply on that page.
 */
export function RedirectIfSignedIn() {
  const session = useSession();
  const location = useLocation();
  if (session.status === 'loading') return <FullPageSpinner />;
  if (session.me) {
    return <Navigate to={returnPathFrom(location.state) ?? homePathFor(session.me)} replace />;
  }
  return <Outlet />;
}

/** `/` → the right home for whoever is signed in (or /login). */
export function RootRedirect() {
  const gate = useSessionGate();
  if (!gate.me) return gate.element;
  return <Navigate to={homePathFor(gate.me)} replace />;
}
