import '@testing-library/jest-dom/vitest';
import { cleanup, configure } from '@testing-library/react';
import { afterEach, beforeEach, vi } from 'vitest';
import { setClockSetting } from '@/mocks/clock';

/**
 * Every test starts at the same instant: Friday 11 December 2026, 2:20 PM IST (the mock server
 * clock's default). Only `Date` is faked, and it keeps ticking in real time, so elapsed-time logic
 * (server-anchored clocks, toasts, polling) still works, but nothing depends on the wall clock:
 * a run after 8 PM, across IST midnight, on a weekend or in a new year sees the same day.
 * Tests that need another instant call `vi.setSystemTime()` (or `vi.useFakeTimers()` themselves).
 */
export const TEST_NOW = new Date('2026-12-11T14:20:00+05:30');

function freezeClock() {
  vi.useFakeTimers({ toFake: ['Date'], shouldAdvanceTime: true, now: TEST_NOW });
  // Re-anchor the mock server clock ("14:20" by default) to the frozen device clock.
  setClockSetting('14:20');
}

freezeClock();
beforeEach(freezeClock);

// findBy*/waitFor default to 1 s; MSW round trips plus React re-renders take longer than that when
// the whole suite runs in parallel. The first test of a file that renders the whole app also pays
// for importing its lazy page, which took over 4 s on an 8-core runner with every worker busy, so
// allow 10 s (a real hang still fails inside the 20 s testTimeout).
configure({ asyncUtilTimeout: 10_000 });

afterEach(() => {
  cleanup();
  localStorage.clear();
  vi.useRealTimers();
});
