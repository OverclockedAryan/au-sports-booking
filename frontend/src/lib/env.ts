/** Mock areas (see frontend/README.md): each one is a group of API paths served by MSW. */
export const MOCK_AREAS = [
  'auth',
  'onboarding',
  'booking',
  'myBookings',
  'staffToday',
  'idChecks',
  'idCheckTools',
  'staffSetup',
  'staffReports',
] as const;
export type MockArea = (typeof MOCK_AREAS)[number];

/**
 * Parse `VITE_MOCK_AREAS`. Unset = every area (so `VITE_USE_MOCKS=true` alone behaves as before);
 * an empty string = no areas (MSW does not start). Unknown names are ignored.
 */
export function parseMockAreas(raw: string | undefined): readonly MockArea[] {
  if (raw === undefined) return MOCK_AREAS;
  const wanted = raw
    .split(',')
    .map((part) => part.trim())
    .filter(Boolean);
  return MOCK_AREAS.filter((area) => wanted.includes(area));
}

// Dev server only, like main.tsx: a production build never mocks, even if VITE_USE_MOCKS=true leaks in
// from .env / .env.local (which Vite also loads for `vite build`).
const mockAreas =
  import.meta.env.DEV && import.meta.env.VITE_USE_MOCKS === 'true'
    ? parseMockAreas(import.meta.env.VITE_MOCK_AREAS)
    : [];

/** Typed access to build-time environment variables. */
export const env = {
  /** Base of the versioned API, default `/api/v1` (api-design.md). */
  apiBaseUrl: (import.meta.env.VITE_API_BASE_URL ?? '/api/v1').replace(/\/+$/, ''),
  /** Dev server only: `VITE_USE_MOCKS=true` and at least one area listed in `VITE_MOCK_AREAS`. */
  useMocks: mockAreas.length > 0,
  /** Areas served by MSW; every other `/api/v1/*` request goes to the real backend. */
  mockAreas: mockAreas,
  /** True when the `auth` area is mocked: /login then offers the mock sign-in, not Google. */
  authMocked: mockAreas.includes('auth'),
  /** Google OAuth client ID (same value as the backend's GOOGLE_CLIENT_ID). Empty when unset. */
  googleClientId: (import.meta.env.VITE_GOOGLE_CLIENT_ID ?? '').trim(),
  isDev: import.meta.env.DEV,
} as const;
