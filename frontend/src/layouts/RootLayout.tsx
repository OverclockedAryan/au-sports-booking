import { lazy, Suspense } from 'react';
import { Outlet, ScrollRestoration } from 'react-router';
import { SessionProvider } from '@/auth/SessionProvider';
import { env } from '@/lib/env';
import { SkipLink } from './components/SkipLink';
import { useRouteHandle } from './routeHandle';

// Inline env check so production builds drop the dev-only persona switcher.
const PersonaSwitcher =
  import.meta.env.DEV && import.meta.env.VITE_USE_MOCKS === 'true'
    ? lazy(() => import('@/dev/PersonaSwitcher'))
    : null;

/** Root route: session, document title, skip link, scroll restoration, dev persona switcher. */
export function RootLayout() {
  const { title } = useRouteHandle();
  return (
    <SessionProvider>
      <title>{title ? `${title} · AU Sports Booking` : 'AU Sports Booking'}</title>
      <SkipLink />
      <Outlet />
      <ScrollRestoration />
      {PersonaSwitcher && env.mockAreas.includes('auth') && (
        <Suspense fallback={null}>
          <PersonaSwitcher />
        </Suspense>
      )}
    </SessionProvider>
  );
}
