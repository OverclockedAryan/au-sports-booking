import type { RequestHandler } from 'msw';
import { env, MOCK_AREAS, type MockArea } from '@/lib/env';

/**
 * Which area each API path belongs to (paths are relative to `/api/v1`, as in api-design.md).
 * Handlers are filtered by their path, so the handler files need no reorganising.
 */
const AREA_PATHS: Record<MockArea, RegExp> = {
  auth: /^\/(auth\/[^?]*|me|health)$/,
  onboarding: /^\/(programs|me\/onboarding)$/,
  booking: /^\/(sports|slots|bookings)$/,
  // Not on the backend yet (#52 cancel, #53 My bookings + quota): stays mocked until they land.
  myBookings: /^\/(bookings\/[^?]+|me\/bookings|me\/quota\/[^?]*)$/,
  staffToday: /^\/admin\/(home|bookings\/(today|roster|[^/]+\/override))$/,
  // Built (#172): the list, one student, the photos and approve / reject.
  idChecks: /^\/admin\/users(\/(?!bulk-approve$)[^/?]+(\/status|\/id-card\/[^/?]+)?)?$/,
  // Not built yet: bulk approve (#41), corrections (#42), photo deletion (#44).
  idCheckTools: /^\/admin\/users\/(bulk-approve|[^/?]+\/verification|[^/?]+\/id-card)$/,
  staffSetup: /^\/admin\/((blocks|sports|venues|programs|staff)(\/[^?]*)?|settings)$/,
  staffReports: /^\/admin\/(bookings\/history|analytics|audit-logs|email-outbox(\/[^?]*)?)$/,
};

/** The area an API path (relative to the base, e.g. `/me/bookings`) belongs to, if any. */
export function areaForPath(relativePath: string): MockArea | null {
  return MOCK_AREAS.find((area) => AREA_PATHS[area].test(relativePath)) ?? null;
}

/** Strip everything up to and including the API base (`*`/origin prefix of MSW paths, or a URL pathname). */
export function relativeApiPath(fullPath: string): string | null {
  let base = env.apiBaseUrl;
  if (/^https?:\/\//.test(base)) base = new URL(base).pathname.replace(/\/+$/, '');
  const index = fullPath.indexOf(base);
  if (index === -1) return null;
  return fullPath.slice(index + base.length) || '/';
}

/** Keep only the handlers whose path belongs to one of `areas` (drops latency and 501 catch-alls). */
export function filterHandlersByAreas(
  handlers: readonly RequestHandler[],
  areas: readonly MockArea[],
): RequestHandler[] {
  return handlers.filter((handler) => {
    const path = (handler.info as { path?: unknown }).path;
    if (typeof path !== 'string') return false;
    const relative = relativeApiPath(path);
    const area = relative === null ? null : areaForPath(relative);
    return area !== null && areas.includes(area);
  });
}
