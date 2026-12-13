import { afterEach, describe, expect, it } from 'vitest';
import { checkCsrf, MOCK_CSRF_TOKEN } from './utils';

const post = (token?: string) =>
  new Request('http://localhost/api/v1/bookings', {
    method: 'POST',
    headers: token === undefined ? {} : { 'X-CSRF-Token': token },
  });

const clearCookie = () => {
  document.cookie = 'csrf_token=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/';
};

describe('checkCsrf (mock double-submit check)', () => {
  afterEach(clearCookie);

  it('accepts the mock token and the cookie value from a real sign-in', () => {
    expect(checkCsrf(post(MOCK_CSRF_TOKEN))).toBeNull();
    document.cookie = 'csrf_token=nonce.sig; path=/';
    expect(checkCsrf(post('nonce.sig'))).toBeNull();
  });

  it('refuses a missing or different token with 403 CSRF_FAILED', async () => {
    document.cookie = 'csrf_token=nonce.sig; path=/';
    for (const request of [post(), post('other.sig'), post('')]) {
      const response = checkCsrf(request)!;
      expect(response.status).toBe(403);
      await expect(response.json()).resolves.toMatchObject({ error_code: 'CSRF_FAILED' });
    }
  });

  it('answers 403 CSRF_FAILED for a malformed cookie instead of throwing', () => {
    document.cookie = 'csrf_token=%E0%A4%A; path=/';
    const response = checkCsrf(post('something-else'));
    expect(response?.status).toBe(403);
    // The raw value still matches itself, as on the real API (it compares the raw cookie).
    expect(checkCsrf(post('%E0%A4%A'))).toBeNull();
  });
});
