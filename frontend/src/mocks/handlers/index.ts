import { delay, http } from 'msw';
import type { MockArea } from '@/lib/env';
import { areaForPath, filterHandlersByAreas, relativeApiPath } from '../areas';
import { api, apiError, MOCK_LATENCY_MS } from '../utils';
import { authHandlers } from './auth';
import { bookingHandlers } from './booking';
import { staffAdminHandlers } from './staffAdmin';
import { staffHistoryHandlers } from './staffHistory';
import { staffOpsHandlers } from './staffOps';
import { studentHandlers } from './student';

/**
 * All mock API handlers. Order matters:
 * 1. latency (falls through to the next handler because it returns nothing),
 * 2. the area files,
 * 3. a catch-all so unimplemented endpoints fail loudly with 501 instead of hitting the network.
 */
export const handlers = [
  http.all(api('/*'), async () => {
    await delay(MOCK_LATENCY_MS);
  }),
  ...authHandlers,
  ...studentHandlers,
  ...bookingHandlers,
  ...staffHistoryHandlers,
  ...staffOpsHandlers,
  ...staffAdminHandlers,
  http.all(api('/*'), ({ request }) =>
    apiError(
      501,
      'NOT_IMPLEMENTED',
      `Mock handler not written yet: ${request.method} ${new URL(request.url).pathname}`,
    ),
  ),
];

/**
 * Handlers for the per-area mock switch (`VITE_MOCK_AREAS`): only the listed areas, a latency
 * handler that delays just those requests, and no 501 catch-all, so every other request is
 * bypassed to the real backend (`onUnhandledRequest: 'bypass'`).
 */
export function handlersForAreas(areas: readonly MockArea[]) {
  const latency = http.all(api('/*'), async ({ request }) => {
    const relative = relativeApiPath(new URL(request.url).pathname);
    const area = relative === null ? null : areaForPath(relative);
    if (area && areas.includes(area)) await delay(MOCK_LATENCY_MS);
  });
  return [latency, ...filterHandlersByAreas(handlers, areas)];
}
