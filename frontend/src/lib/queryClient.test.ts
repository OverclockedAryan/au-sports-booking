import { focusManager, QueryObserver } from '@tanstack/react-query';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiError } from '@/lib/api/client';
import { couldntRefresh } from '@/lib/api/queries';
import { createQueryClient } from './queryClient';

describe('createQueryClient defaults', () => {
  afterEach(() => {
    focusManager.setFocused(undefined);
    vi.useRealTimers();
  });

  it('retries network/5xx once and never 4xx; mutations are never retried', () => {
    const { queries, mutations } = createQueryClient().getDefaultOptions();
    const retry = queries!.retry as (count: number, error: unknown) => boolean;
    expect(retry(0, new ApiError(0, 'NETWORK_ERROR', 'x'))).toBe(true);
    expect(retry(0, new ApiError(0, 'TIMEOUT', 'x'))).toBe(true);
    expect(retry(0, new ApiError(502, 'SERVER_ERROR', 'x'))).toBe(true);
    expect(retry(1, new ApiError(502, 'SERVER_ERROR', 'x'))).toBe(false);
    for (const status of [400, 401, 403, 404, 409, 422, 429]) {
      expect(retry(0, new ApiError(status, 'X', 'x'))).toBe(false);
    }
    expect(mutations!.retry).toBe(false);
    expect(queries!.refetchIntervalInBackground).toBe(false);
    expect(queries!.refetchOnWindowFocus).toBe(true);
  });

  it('a polling query stops while the tab is hidden and refetches when it is shown again', async () => {
    vi.useFakeTimers();
    const client = createQueryClient();
    client.mount(); // as QueryClientProvider does: listens to focus changes
    const queryFn = vi.fn(() => Promise.resolve(Date.now()));
    const observer = new QueryObserver(client, {
      queryKey: ['poll'],
      queryFn,
      refetchInterval: 15_000,
      staleTime: 0,
    });
    const unsubscribe = observer.subscribe(() => {});
    await vi.advanceTimersByTimeAsync(0);
    expect(queryFn).toHaveBeenCalledTimes(1);
    await vi.advanceTimersByTimeAsync(15_000);
    expect(queryFn).toHaveBeenCalledTimes(2);

    focusManager.setFocused(false); // tab hidden
    await vi.advanceTimersByTimeAsync(120_000);
    expect(queryFn).toHaveBeenCalledTimes(2);

    focusManager.setFocused(true); // back in front: refetch on focus, then polling resumes
    await vi.advanceTimersByTimeAsync(0);
    expect(queryFn).toHaveBeenCalledTimes(3);
    await vi.advanceTimersByTimeAsync(15_000);
    expect(queryFn).toHaveBeenCalledTimes(4);
    unsubscribe();
    client.unmount();
  });

  it('a failed poll keeps the last good data and couldntRefresh() reports it', async () => {
    vi.useFakeTimers();
    const client = createQueryClient();
    let fail = false;
    const observer = new QueryObserver(client, {
      queryKey: ['poll-fail'],
      queryFn: () =>
        fail ? Promise.reject(new ApiError(400, 'X', 'x')) : Promise.resolve('good data'),
      refetchInterval: 15_000,
      staleTime: 0,
    });
    const unsubscribe = observer.subscribe(() => {});
    await vi.advanceTimersByTimeAsync(0);
    expect(couldntRefresh(observer.getCurrentResult())).toBe(false);
    fail = true;
    await vi.advanceTimersByTimeAsync(15_000);
    const result = observer.getCurrentResult();
    expect(result.data).toBe('good data');
    expect(couldntRefresh(result)).toBe(true);
    fail = false;
    await vi.advanceTimersByTimeAsync(15_000);
    expect(couldntRefresh(observer.getCurrentResult())).toBe(false);
    unsubscribe();
  });
});
