import { useEffect, useState } from 'react';
import { ApiError, DEFAULT_RETRY_AFTER_SECONDS } from './client';

/** setTimeout fires at once for delays above 2^31 - 1 ms (about 24.8 days), so wait in steps. */
const MAX_TIMER_MS = 2 ** 31 - 1;

/**
 * `true` while a 429 `RATE_LIMITED` error is cooling down: disable the button, and it re-enables
 * itself after `Retry-After` seconds (default 5). Pass the mutation's `error`.
 */
export function useRetryAfter(error: unknown): boolean {
  const limited = error instanceof ApiError && error.code === 'RATE_LIMITED';
  const seconds = limited ? (error.retryAfterSeconds ?? DEFAULT_RETRY_AFTER_SECONDS) : 0;
  const [expired, setExpired] = useState<unknown>(null);

  useEffect(() => {
    if (!limited) return;
    let remaining = seconds * 1000;
    let timer: ReturnType<typeof setTimeout>;
    const wait = () => {
      const step = Math.min(remaining, MAX_TIMER_MS);
      remaining -= step;
      timer = setTimeout(() => (remaining > 0 ? wait() : setExpired(error)), step);
    };
    wait();
    return () => clearTimeout(timer);
  }, [error, limited, seconds]);

  return limited && expired !== error;
}
