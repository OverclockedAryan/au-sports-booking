import { describe, expect, it } from 'vitest';
import { ApiError } from './api/client';
import { createQueryClient } from './queryClient';

const retry = createQueryClient().getDefaultOptions().queries!.retry as (
  failureCount: number,
  error: unknown,
) => boolean;

describe('createQueryClient retry policy', () => {
  it('never retries a 4xx (it will not change on its own), including 401/403/409/429', () => {
    for (const status of [400, 401, 403, 404, 409, 422, 429]) {
      expect(retry(0, new ApiError(status, 'X', 'x'))).toBe(false);
    }
  });

  it('retries a network failure or 5xx exactly once', () => {
    const network = new ApiError(0, 'NETWORK_ERROR', 'offline');
    expect(retry(0, network)).toBe(true);
    expect(retry(1, network)).toBe(false);
    expect(retry(0, new ApiError(503, 'SERVICE_UNAVAILABLE', 'busy'))).toBe(true);
    expect(retry(1, new ApiError(500, 'SERVER_ERROR', 'boom'))).toBe(false);
    expect(retry(0, new TypeError('x'))).toBe(true);
  });

  it('does not retry mutations (no duplicate bookings from a retry)', () => {
    expect(createQueryClient().getDefaultOptions().mutations?.retry).toBe(false);
  });
});
