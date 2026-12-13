import { defineConfig, mergeConfig } from 'vitest/config';
import viteConfig from './vite.config.ts';

export default mergeConfig(
  viteConfig,
  defineConfig({
    test: {
      environment: 'jsdom',
      setupFiles: ['./src/test/setup.ts'],
      include: ['src/**/*.test.{ts,tsx}'],
      css: false,
      restoreMocks: true,
      unstubGlobals: true,
      // Page tests render whole flows (router + TanStack Query + MSW + user-event). Alone they take
      // 0.5–4 s, but with every file running in parallel workers on a shared CI runner the first
      // test of a file (cold module graph + jsdom) regularly went past the 5 s default.
      testTimeout: 20_000,
    },
  }),
);
