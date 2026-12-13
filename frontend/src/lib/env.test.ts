import { afterEach, describe, expect, it, vi } from 'vitest';

/** `env` is computed once at import, so each case re-imports it with stubbed variables. */
async function loadEnv(vars: Record<string, string | boolean | undefined>) {
  vi.resetModules();
  for (const [key, value] of Object.entries(vars)) vi.stubEnv(key, value as string);
  return (await import('./env')).env;
}

describe('env', () => {
  afterEach(() => {
    vi.unstubAllEnvs();
    vi.resetModules();
  });

  it('in development, VITE_USE_MOCKS=true serves the listed areas', async () => {
    const env = await loadEnv({ DEV: true, VITE_USE_MOCKS: 'true', VITE_MOCK_AREAS: 'staffSetup' });
    expect(env.useMocks).toBe(true);
    expect(env.mockAreas).toEqual(['staffSetup']);
  });

  it('VITE_USE_MOCKS other than "true" means no mocks whatever VITE_MOCK_AREAS says', async () => {
    for (const flag of ['false', 'TRUE', '1', '']) {
      const env = await loadEnv({ DEV: true, VITE_USE_MOCKS: flag, VITE_MOCK_AREAS: 'auth' });
      expect(env.useMocks).toBe(false);
      expect(env.mockAreas).toEqual([]);
    }
  });

  it('a production build never mocks, even with VITE_USE_MOCKS=true in .env.local', async () => {
    const env = await loadEnv({ DEV: false, VITE_USE_MOCKS: 'true', VITE_MOCK_AREAS: 'auth' });
    expect(env.useMocks).toBe(false);
    expect(env.mockAreas).toEqual([]);
  });

  it('trims trailing slashes from VITE_API_BASE_URL', async () => {
    const env = await loadEnv({ VITE_API_BASE_URL: 'http://localhost:8000/api/v1///' });
    expect(env.apiBaseUrl).toBe('http://localhost:8000/api/v1');
  });
});
