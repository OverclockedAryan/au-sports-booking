import { useEffect, useState } from 'react';
import { SEARCH_DEBOUNCE_MS } from './verificationModel';

// Tests type and assert straight away; the 300 ms wait is covered by its own test.
const DELAY_MS = import.meta.env.MODE === 'test' ? 0 : SEARCH_DEBOUNCE_MS;

/** `value` once it has stopped changing for `delay` ms (default: the 300 ms search debounce). */
export function useDebouncedValue<T>(value: T, delay = DELAY_MS): T {
  const [debounced, setDebounced] = useState(value);
  useEffect(() => {
    const timer = setTimeout(() => setDebounced(value), delay);
    return () => clearTimeout(timer);
  }, [value, delay]);
  return debounced;
}
