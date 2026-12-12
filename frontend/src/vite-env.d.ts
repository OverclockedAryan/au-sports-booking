/// <reference types="vite/client" />

interface ImportMetaEnv {
  /** Base of the versioned API, e.g. `/api/v1` (default). The client calls `${VITE_API_BASE_URL}/me`. */
  readonly VITE_API_BASE_URL?: string;
  /** `'true'` starts the MSW mock backend in the browser. */
  readonly VITE_USE_MOCKS?: string;
  /** Comma-separated mock areas (auth, onboarding, booking, staffToday, idChecks, idCheckTools, staffSetup, staffReports). */
  readonly VITE_MOCK_AREAS?: string;
}

interface ImportMeta {
  readonly env: ImportMetaEnv;
}
