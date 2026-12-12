import { getResponse } from 'msw';
import { setupWorker } from 'msw/browser';
import { env } from '@/lib/env';
import { handlersForAreas } from './handlers';
import { ensureMockCsrfCookie } from './utils';

/** Only the areas listed in VITE_MOCK_AREAS; everything else reaches the real API. */
const handlers = handlersForAreas(env.mockAreas);

export const worker = setupWorker(...handlers);

/**
 * Fallback when a Service Worker can't be registered (plain-http LAN address on a phone,
 * embedded browsers, some private modes): route `window.fetch` through the same handlers.
 * `<img src>` requests are not intercepted in this mode.
 */
function patchFetch(): void {
  const originalFetch = window.fetch.bind(window);
  window.fetch = async (input: RequestInfo | URL, init?: RequestInit) => {
    const response = await getResponse(handlers, new Request(input, init));
    return response ?? originalFetch(input, init);
  };
}

/** Start the mock backend (called from main.tsx only when VITE_USE_MOCKS === 'true'). */
export async function startMockWorker(): Promise<void> {
  if (env.mockAreas.includes('auth')) ensureMockCsrfCookie();
  try {
    await worker.start({
      onUnhandledRequest: 'bypass',
      serviceWorker: { url: '/mockServiceWorker.js' },
      quiet: true,
    });
    console.info(
      `[mocks] MSW serves: ${env.mockAreas.join(', ')}. Other /api requests go to the real backend.`,
    );
  } catch (error) {
    console.warn('[mocks] Service Worker unavailable; mocking window.fetch instead.', error);
    patchFetch();
  }
}
