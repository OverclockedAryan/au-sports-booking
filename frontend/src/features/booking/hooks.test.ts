import { act, renderHook } from '@testing-library/react';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { useServerNow } from './hooks';

describe('useServerNow (server clock + elapsed device time)', () => {
  afterEach(() => vi.useRealTimers());

  it('is server_time plus the time since the response arrived, re-rendering every 15 s', () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-12-11T09:00:00Z'));
    const receivedAt = Date.now();
    const { result } = renderHook(() => useServerNow('2026-12-11T23:59:50+05:30', receivedAt));
    expect(result.current).toBe(Date.parse('2026-12-11T23:59:50+05:30'));
    act(() => {
      vi.advanceTimersByTime(15_000);
    });
    // Crosses IST midnight on the server clock, whatever the device's date says.
    expect(result.current).toBe(Date.parse('2026-12-12T00:00:05+05:30'));
  });

  it('ignores a wrong device clock: only the elapsed time counts', () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('1999-01-01T00:00:00Z')); // phone clock 27 years off
    const receivedAt = Date.now();
    const { result } = renderHook(() => useServerNow('2026-12-11T14:20:00+05:30', receivedAt));
    act(() => {
      vi.advanceTimersByTime(30_000);
    });
    expect(result.current).toBe(Date.parse('2026-12-11T14:20:30+05:30'));
  });

  it('never goes backwards when the device clock is behind the response time', () => {
    vi.useFakeTimers();
    vi.setSystemTime(new Date('2026-12-11T09:00:00Z'));
    const { result } = renderHook(() =>
      useServerNow('2026-12-11T14:20:00+05:30', Date.now() + 60_000),
    );
    expect(result.current).toBe(Date.parse('2026-12-11T14:20:00+05:30'));
  });

  it('is undefined until there is a server time', () => {
    const { result } = renderHook(() => useServerNow(undefined, 0));
    expect(result.current).toBeUndefined();
  });
});
