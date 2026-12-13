import { act, renderHook } from '@testing-library/react';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from './client';
import { useRetryAfter } from './useRetryAfter';

const limited = (retryAfterSeconds?: number) =>
  new ApiError(429, 'RATE_LIMITED', 'slow', undefined, { retryAfterSeconds });

describe('useRetryAfter', () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it('is false for no error and for errors other than RATE_LIMITED', () => {
    const { result, rerender } = renderHook(({ error }) => useRetryAfter(error), {
      initialProps: { error: null as unknown },
    });
    expect(result.current).toBe(false);
    rerender({ error: new ApiError(409, 'SLOT_FULL', 'x') });
    expect(result.current).toBe(false);
    rerender({ error: new Error('boom') });
    expect(result.current).toBe(false);
  });

  it('stays true for Retry-After seconds, then turns false', () => {
    const error = limited(12);
    const { result } = renderHook(() => useRetryAfter(error));
    expect(result.current).toBe(true);
    act(() => {
      vi.advanceTimersByTime(11_999);
    });
    expect(result.current).toBe(true);
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(result.current).toBe(false);
  });

  it('defaults to 5 s when the error carries no Retry-After', () => {
    const error = limited(undefined);
    const { result } = renderHook(() => useRetryAfter(error));
    act(() => {
      vi.advanceTimersByTime(4_999);
    });
    expect(result.current).toBe(true);
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(result.current).toBe(false);
  });

  it('a new 429 starts a new wait', () => {
    const { result, rerender } = renderHook(
      ({ error }: { error: unknown }) => useRetryAfter(error),
      {
        initialProps: { error: limited(2) },
      },
    );
    act(() => {
      vi.advanceTimersByTime(2_000);
    });
    expect(result.current).toBe(false);
    rerender({ error: limited(3) });
    expect(result.current).toBe(true);
    act(() => {
      vi.advanceTimersByTime(3_000);
    });
    expect(result.current).toBe(false);
  });

  it('a huge Retry-After keeps the button disabled instead of overflowing the timer', () => {
    // setTimeout delays above 2^31 - 1 ms overflow and fire at once.
    const error = limited(3_000_000);
    const { result } = renderHook(() => useRetryAfter(error));
    act(() => {
      vi.advanceTimersByTime(60_000);
    });
    expect(result.current).toBe(true);
    act(() => {
      vi.advanceTimersByTime(3_000_000_000 - 60_001);
    });
    expect(result.current).toBe(true);
    act(() => {
      vi.advanceTimersByTime(1);
    });
    expect(result.current).toBe(false);
  });
});
