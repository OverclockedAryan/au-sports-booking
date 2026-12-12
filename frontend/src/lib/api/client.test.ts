import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import {
  ACCESS_DENIED_EVENT,
  ApiError,
  apiFetch,
  apiUrl,
  isApiError,
  SESSION_EXPIRED_EVENT,
} from './client';

function jsonResponse(body: unknown, status = 200) {
  return new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json' },
  });
}

describe('apiUrl', () => {
  it('prefixes /api/v1 and skips empty query values', () => {
    expect(apiUrl('/slots', { sport_id: 1, date: undefined, q: '' })).toBe(
      '/api/v1/slots?sport_id=1',
    );
    expect(apiUrl('/admin/users', { status: 'PENDING', ids: ['a', 'b'] })).toBe(
      '/api/v1/admin/users?status=PENDING&ids=a&ids=b',
    );
  });
});

describe('apiFetch', () => {
  const fetchMock = vi.fn<typeof fetch>();

  beforeEach(() => {
    vi.stubGlobal('fetch', fetchMock);
    document.cookie = 'csrf_token=abc123; path=/';
  });

  afterEach(() => {
    fetchMock.mockReset();
    document.cookie = 'csrf_token=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/';
  });

  it('returns parsed JSON and sends cookies', async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({ ok: true }));
    await expect(apiFetch('/me')).resolves.toEqual({ ok: true });
    const [url, init] = fetchMock.mock.calls[0];
    expect(url).toBe('/api/v1/me');
    expect(init?.credentials).toBe('include');
    expect(new Headers(init?.headers).has('X-CSRF-Token')).toBe(false);
  });

  it('adds X-CSRF-Token from the csrf_token cookie on mutations and sends JSON', async () => {
    fetchMock.mockResolvedValueOnce(jsonResponse({ id: 'b-1' }, 201));
    await apiFetch('/bookings', { method: 'POST', body: { venue_id: 1 } });
    const init = fetchMock.mock.calls[0][1]!;
    const headers = new Headers(init.headers);
    expect(headers.get('X-CSRF-Token')).toBe('abc123');
    expect(headers.get('Content-Type')).toBe('application/json');
    expect(init.body).toBe(JSON.stringify({ venue_id: 1 }));
  });

  it('parses the documented error envelope into ApiError', async () => {
    fetchMock.mockResolvedValueOnce(
      jsonResponse(
        {
          error_code: 'SLOT_FULL',
          message: 'Sorry, that spot just went.',
          details: { venue_id: 1 },
        },
        409,
      ),
    );
    const error = await apiFetch('/bookings', { method: 'POST', body: {} }).catch(
      (e: unknown) => e,
    );
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({
      status: 409,
      code: 'SLOT_FULL',
      message: 'Sorry, that spot just went.',
      details: { venue_id: 1 },
    });
    expect(isApiError(error, 'SLOT_FULL')).toBe(true);
    expect(isApiError(error, 'QUOTA_EXCEEDED')).toBe(false);
  });

  it('maps FastAPI 422 validation errors', async () => {
    const detail = [{ loc: ['body', 'venue_id'], msg: 'field required', type: 'missing' }];
    fetchMock.mockResolvedValueOnce(jsonResponse({ detail }, 422));
    await expect(apiFetch('/bookings', { method: 'POST', body: {} })).rejects.toMatchObject({
      status: 422,
      code: 'VALIDATION_ERROR',
      details: detail,
    });
  });

  it('falls back to a status-based code for non-JSON errors', async () => {
    fetchMock.mockResolvedValueOnce(new Response('<html>Bad gateway</html>', { status: 502 }));
    await expect(apiFetch('/me')).rejects.toMatchObject({ status: 502, code: 'SERVER_ERROR' });
  });

  describe('error bodies that are not the JSON envelope', () => {
    const raw = (body: string, status: number, type = 'application/json') =>
      new Response(body, { status, headers: { 'Content-Type': type } });

    it.each([
      ['HTML 500', raw('<html>oops</html>', 500, 'text/html'), 500, 'SERVER_ERROR'],
      ['empty 503', raw('', 503, 'text/plain'), 503, 'SERVICE_UNAVAILABLE'],
      ['truncated JSON', raw('{"error_code": "SLOT_', 409), 409, 'UNKNOWN_ERROR'],
      ['JSON null', raw('null', 400), 400, 'UNKNOWN_ERROR'],
      ['JSON string', raw('"SLOT_FULL"', 409), 409, 'UNKNOWN_ERROR'],
      ['JSON array', raw('[{"error_code":"SLOT_FULL"}]', 409), 409, 'UNKNOWN_ERROR'],
      ['numeric code', raw('{"error_code": 409, "message": "x"}', 409), 409, 'UNKNOWN_ERROR'],
      ['object detail', raw('{"detail": {"a": 1}}', 400), 400, 'UNKNOWN_ERROR'],
      ['nginx 429 HTML', raw('<html>429</html>', 429, 'text/html'), 429, 'RATE_LIMITED'],
      ['plain 404', raw('Not Found', 404, 'text/plain'), 404, 'NOT_FOUND'],
      ['plain 405', raw('Method Not Allowed', 405, 'text/plain'), 405, 'METHOD_NOT_ALLOWED'],
    ])('%s gives an ApiError with a status-based code', async (_name, response, status, code) => {
      fetchMock.mockResolvedValueOnce(response);
      const error = await apiFetch('/bookings', { method: 'POST', body: {} }).catch(
        (e: unknown) => e,
      );
      expect(error).toBeInstanceOf(ApiError);
      expect(error).toMatchObject({
        status,
        code,
        message: 'Something went wrong. Please try again.',
      });
    });

    it('keeps a prototype-looking error_code as an unknown code and the server message', async () => {
      fetchMock.mockResolvedValueOnce(
        jsonResponse({ error_code: '__proto__', message: 'server words' }, 400),
      );
      await expect(apiFetch('/x')).rejects.toMatchObject({
        code: '__proto__',
        message: 'server words',
      });
    });

    it('reads request_id from the body when the header is missing', async () => {
      fetchMock.mockResolvedValueOnce(
        jsonResponse(
          { error_code: 'SERVICE_UNAVAILABLE', message: 'x', request_id: 'r-1234567' },
          503,
        ),
      );
      await expect(apiFetch('/auth/google', { method: 'POST' })).rejects.toMatchObject({
        requestId: 'r-1234567',
      });
    });

    it('a 401 with an HTML body still ends the session; a 403 HTML body is FORBIDDEN', async () => {
      const expired = vi.fn();
      const denied = vi.fn();
      window.addEventListener(SESSION_EXPIRED_EVENT, expired);
      window.addEventListener(ACCESS_DENIED_EVENT, denied);
      fetchMock
        .mockResolvedValueOnce(raw('<html>401</html>', 401, 'text/html'))
        .mockResolvedValueOnce(raw('<html>403</html>', 403, 'text/html'));
      await expect(apiFetch('/me/bookings')).rejects.toMatchObject({ code: 'UNAUTHENTICATED' });
      await expect(apiFetch('/me/bookings')).rejects.toMatchObject({ code: 'FORBIDDEN' });
      expect(expired).toHaveBeenCalledTimes(1);
      expect(denied).toHaveBeenCalledTimes(1);
      window.removeEventListener(SESSION_EXPIRED_EVENT, expired);
      window.removeEventListener(ACCESS_DENIED_EVENT, denied);
    });

    it('a 2xx whose JSON is broken rejects instead of resolving with garbage', async () => {
      fetchMock.mockResolvedValueOnce(raw('{"venues": [', 200));
      await expect(apiFetch('/slots')).rejects.toBeInstanceOf(SyntaxError);
    });
  });

  it('turns network failures into NETWORK_ERROR', async () => {
    fetchMock.mockRejectedValueOnce(new TypeError('Failed to fetch'));
    await expect(apiFetch('/me')).rejects.toMatchObject({ status: 0, code: 'NETWORK_ERROR' });
  });

  it('dispatches the session-expired event on 401 (unless silenced)', async () => {
    const listener = vi.fn();
    window.addEventListener(SESSION_EXPIRED_EVENT, listener);
    fetchMock.mockResolvedValueOnce(
      jsonResponse({ error_code: 'UNAUTHENTICATED', message: 'Please sign in.' }, 401),
    );
    await expect(apiFetch('/me/bookings')).rejects.toMatchObject({ code: 'UNAUTHENTICATED' });
    expect(listener).toHaveBeenCalledTimes(1);

    fetchMock.mockResolvedValueOnce(
      jsonResponse({ error_code: 'UNAUTHENTICATED', message: 'Please sign in.' }, 401),
    );
    await expect(apiFetch('/me', { silent401: true })).rejects.toMatchObject({ status: 401 });
    expect(listener).toHaveBeenCalledTimes(1);
    window.removeEventListener(SESSION_EXPIRED_EVENT, listener);
  });

  it('returns undefined for 204 No Content', async () => {
    fetchMock.mockResolvedValueOnce(new Response(null, { status: 204 }));
    await expect(apiFetch('/auth/logout', { method: 'POST' })).resolves.toBeUndefined();
  });

  it('sends the CSRF header on POST, PATCH and DELETE but not on GET', async () => {
    for (const method of ['GET', 'POST', 'PATCH', 'DELETE'] as const) {
      fetchMock.mockResolvedValueOnce(jsonResponse({}));
      await apiFetch('/x', { method });
    }
    const sent = fetchMock.mock.calls.map(([, init]) =>
      new Headers(init?.headers).get('X-CSRF-Token'),
    );
    expect(sent).toEqual([null, 'abc123', 'abc123', 'abc123']);
  });

  describe('malformed csrf_token cookie', () => {
    const sentToken = () => new Headers(fetchMock.mock.calls[0][1]?.headers).get('X-CSRF-Token');

    it('sends a value with broken percent-encoding as-is instead of throwing a URIError', async () => {
      document.cookie = 'csrf_token=%E0%A4%A; path=/';
      fetchMock.mockResolvedValueOnce(jsonResponse({ id: 'b-1' }, 201));
      await expect(apiFetch('/bookings', { method: 'POST', body: {} })).resolves.toEqual({
        id: 'b-1',
      });
      expect(sentToken()).toBe('%E0%A4%A');
    });

    it('leaves out a value that cannot be a header (non-ASCII) and lets the API answer', async () => {
      document.cookie = 'csrf_token=%E2%82%AC; path=/';
      fetchMock.mockResolvedValueOnce(jsonResponse({ id: 'b-1' }, 201));
      await expect(apiFetch('/bookings', { method: 'POST', body: {} })).resolves.toEqual({
        id: 'b-1',
      });
      expect(sentToken()).toBeNull();
    });

    it('surfaces CSRF_FAILED (an ApiError) when the API refuses the malformed token', async () => {
      document.cookie = 'csrf_token=%zz; path=/';
      fetchMock.mockImplementation(() =>
        Promise.resolve(jsonResponse({ error_code: 'CSRF_FAILED', message: 'x' }, 403)),
      );
      await expect(apiFetch('/bookings', { method: 'POST', body: {} })).rejects.toMatchObject({
        code: 'CSRF_FAILED',
      });
      expect(fetchMock).toHaveBeenCalledTimes(3); // request, GET /me, one retry
    });
  });

  describe('CSRF_FAILED', () => {
    const csrfFailed = () =>
      jsonResponse({ error_code: 'CSRF_FAILED', message: 'Please refresh.' }, 403);

    it('refetches /me once and retries the request once', async () => {
      fetchMock
        .mockResolvedValueOnce(csrfFailed())
        .mockImplementationOnce(() => {
          document.cookie = 'csrf_token=fresh; path=/';
          return Promise.resolve(jsonResponse({ id: 'u' }));
        })
        .mockResolvedValueOnce(jsonResponse({ id: 'b-1' }, 201));
      await expect(apiFetch('/bookings', { method: 'POST', body: {} })).resolves.toEqual({
        id: 'b-1',
      });
      expect(fetchMock.mock.calls.map(([url]) => url)).toEqual([
        '/api/v1/bookings',
        '/api/v1/me',
        '/api/v1/bookings',
      ]);
      expect(new Headers(fetchMock.mock.calls[2][1]?.headers).get('X-CSRF-Token')).toBe('fresh');
    });

    it('gives up after one retry and surfaces CSRF_FAILED', async () => {
      fetchMock
        .mockResolvedValueOnce(csrfFailed())
        .mockResolvedValueOnce(jsonResponse({}))
        .mockResolvedValueOnce(csrfFailed());
      await expect(apiFetch('/bookings', { method: 'POST', body: {} })).rejects.toMatchObject({
        code: 'CSRF_FAILED',
      });
      expect(fetchMock).toHaveBeenCalledTimes(3);
    });

    it('does not retry GET requests', async () => {
      fetchMock.mockResolvedValueOnce(csrfFailed());
      await expect(apiFetch('/me/bookings')).rejects.toMatchObject({ code: 'CSRF_FAILED' });
      expect(fetchMock).toHaveBeenCalledTimes(1);
    });

    it('retries once even when the /me refresh fails, then stops', async () => {
      fetchMock
        .mockResolvedValueOnce(csrfFailed())
        .mockRejectedValueOnce(new TypeError('Failed to fetch'))
        .mockResolvedValueOnce(csrfFailed());
      await expect(apiFetch('/bookings', { method: 'POST', body: {} })).rejects.toMatchObject({
        code: 'CSRF_FAILED',
      });
      expect(fetchMock).toHaveBeenCalledTimes(3);
    });

    it('does not resend again when the retry fails some other way (the server may have applied it)', async () => {
      for (const second of [
        () => Promise.resolve(jsonResponse({ error_code: 'SERVER_ERROR', message: 'x' }, 500)),
        () => Promise.reject(new TypeError('Failed to fetch')),
        () => Promise.resolve(jsonResponse({ error_code: 'SLOT_FULL', message: 'x' }, 409)),
      ]) {
        fetchMock.mockReset();
        fetchMock
          .mockResolvedValueOnce(csrfFailed())
          .mockResolvedValueOnce(jsonResponse({}))
          .mockImplementationOnce(second)
          .mockResolvedValue(jsonResponse({ id: 'never' }, 201));
        await expect(apiFetch('/bookings', { method: 'POST', body: {} })).rejects.toBeInstanceOf(
          ApiError,
        );
        expect(fetchMock).toHaveBeenCalledTimes(3);
      }
    });

    it('a retry that gets 401 fires the session-expired event once', async () => {
      const listener = vi.fn();
      window.addEventListener(SESSION_EXPIRED_EVENT, listener);
      fetchMock
        .mockResolvedValueOnce(csrfFailed())
        .mockResolvedValueOnce(jsonResponse({ error_code: 'UNAUTHENTICATED', message: 'x' }, 401))
        .mockResolvedValueOnce(jsonResponse({ error_code: 'UNAUTHENTICATED', message: 'x' }, 401));
      await expect(apiFetch('/bookings', { method: 'POST', body: {} })).rejects.toMatchObject({
        code: 'UNAUTHENTICATED',
      });
      expect(listener).toHaveBeenCalledTimes(1);
      window.removeEventListener(SESSION_EXPIRED_EVENT, listener);
    });

    it('parallel CSRF failures share one GET /me and each request is retried once', async () => {
      let calls = 0;
      fetchMock.mockImplementation((url) => {
        if (url === '/api/v1/me') return Promise.resolve(jsonResponse({ id: 'u' }));
        calls += 1;
        return Promise.resolve(calls <= 3 ? csrfFailed() : jsonResponse({ ok: calls }, 201));
      });
      await Promise.all([
        apiFetch('/bookings', { method: 'POST', body: { n: 1 } }),
        apiFetch('/bookings', { method: 'POST', body: { n: 2 } }),
        apiFetch('/bookings', { method: 'POST', body: { n: 3 } }),
      ]);
      const urls = fetchMock.mock.calls.map(([url]) => url);
      expect(urls.filter((u) => u === '/api/v1/me')).toHaveLength(1);
      expect(urls.filter((u) => u === '/api/v1/bookings')).toHaveLength(6);
    });

    it('does not resend when the caller aborts during the /me refresh', async () => {
      const controller = new AbortController();
      fetchMock.mockResolvedValueOnce(csrfFailed()).mockImplementationOnce(() => {
        controller.abort();
        return Promise.resolve(jsonResponse({}));
      });
      fetchMock.mockImplementation((_url, init) =>
        init?.signal?.aborted
          ? Promise.reject(new DOMException('aborted', 'AbortError'))
          : Promise.resolve(jsonResponse({ id: 'b' }, 201)),
      );
      await expect(
        apiFetch('/bookings', { method: 'POST', body: {}, signal: controller.signal }),
      ).rejects.toMatchObject({ name: 'AbortError' });
    });

    it.each([500, 409, 401])(
      'a %i that carries error_code CSRF_FAILED is not resent (only a 403 is refused before the route runs)',
      async (status) => {
        fetchMock.mockResolvedValue(
          jsonResponse({ error_code: 'CSRF_FAILED', message: 'x' }, status),
        );
        await expect(apiFetch('/bookings', { method: 'POST', body: {} })).rejects.toBeInstanceOf(
          ApiError,
        );
        expect(fetchMock).toHaveBeenCalledTimes(1);
      },
    );
  });

  describe('a mutation is sent exactly once when it fails any other way', () => {
    it.each([
      [
        '500',
        () => Promise.resolve(jsonResponse({ error_code: 'SERVER_ERROR', message: 'x' }, 500)),
      ],
      ['502 HTML', () => Promise.resolve(new Response('<html>502</html>', { status: 502 }))],
      ['503', () => Promise.resolve(new Response('', { status: 503 }))],
      ['409', () => Promise.resolve(jsonResponse({ error_code: 'SLOT_FULL', message: 'x' }, 409))],
      [
        '429',
        () => Promise.resolve(jsonResponse({ error_code: 'RATE_LIMITED', message: 'x' }, 429)),
      ],
      ['network', () => Promise.reject(new TypeError('Failed to fetch'))],
      [
        'FORBIDDEN_ROLE',
        () => Promise.resolve(jsonResponse({ error_code: 'FORBIDDEN_ROLE', message: 'x' }, 403)),
      ],
    ])('%s', async (_name, respond) => {
      fetchMock.mockImplementationOnce(respond).mockResolvedValue(jsonResponse({}, 201));
      await expect(apiFetch('/bookings', { method: 'POST', body: {} })).rejects.toBeInstanceOf(
        ApiError,
      );
      expect(fetchMock).toHaveBeenCalledTimes(1);
    });

    it('timeout', async () => {
      vi.spyOn(AbortSignal, 'timeout').mockImplementation(() =>
        AbortSignal.abort(new DOMException('timed out', 'TimeoutError')),
      );
      fetchMock.mockImplementation(() => Promise.reject(new DOMException('x', 'AbortError')));
      await expect(apiFetch('/bookings', { method: 'POST', body: {} })).rejects.toMatchObject({
        code: 'TIMEOUT',
      });
      expect(fetchMock).toHaveBeenCalledTimes(1);
    });
  });

  it('fires one session-expired event per 401 and none for /auth/*', async () => {
    const listener = vi.fn();
    window.addEventListener(SESSION_EXPIRED_EVENT, listener);
    fetchMock.mockImplementation(() =>
      Promise.resolve(jsonResponse({ error_code: 'UNAUTHENTICATED', message: 'x' }, 401)),
    );
    await Promise.allSettled([apiFetch('/a'), apiFetch('/b'), apiFetch('/c')]);
    expect(listener).toHaveBeenCalledTimes(3); // the session hook debounces these into one toast
    listener.mockClear();
    await expect(apiFetch('/auth/google', { method: 'POST' })).rejects.toBeInstanceOf(ApiError);
    expect(listener).not.toHaveBeenCalled();
    window.removeEventListener(SESSION_EXPIRED_EVENT, listener);
  });

  it.each(['FORBIDDEN', 'FORBIDDEN_ROLE', 'ACCOUNT_UNVERIFIED'])(
    'fires the access-denied event for 403 %s but not for other 403s',
    async (code) => {
      const listener = vi.fn();
      window.addEventListener(ACCESS_DENIED_EVENT, listener);
      fetchMock.mockResolvedValueOnce(jsonResponse({ error_code: code, message: 'no' }, 403));
      await expect(apiFetch('/admin/staff')).rejects.toMatchObject({ code });
      expect(listener).toHaveBeenCalledTimes(1);
      fetchMock.mockResolvedValueOnce(
        jsonResponse({ error_code: 'FEATURE_DISABLED', message: 'x' }, 403),
      );
      await expect(apiFetch('/me')).rejects.toBeInstanceOf(ApiError);
      expect(listener).toHaveBeenCalledTimes(1);
      window.removeEventListener(ACCESS_DENIED_EVENT, listener);
    },
  );

  it('reads Retry-After on 429 (default 5 s)', async () => {
    const limited = (headers: Record<string, string>) =>
      new Response(JSON.stringify({ error_code: 'RATE_LIMITED', message: 'slow' }), {
        status: 429,
        headers: { 'Content-Type': 'application/json', ...headers },
      });
    fetchMock.mockResolvedValueOnce(limited({ 'Retry-After': '12' }));
    await expect(apiFetch('/bookings', { method: 'POST', body: {} })).rejects.toMatchObject({
      retryAfterSeconds: 12,
    });
    fetchMock.mockResolvedValueOnce(limited({}));
    await expect(apiFetch('/bookings', { method: 'POST', body: {} })).rejects.toMatchObject({
      retryAfterSeconds: 5,
    });
  });

  it.each([
    ['', 5],
    ['   ', 5],
    ['0x1E', 5],
    ['1e3', 5],
    ['-3', 5],
    ['Wed, 21 Oct 2015 07:28:00 GMT', 5],
    ['Infinity', 5],
    [' 7 ', 7],
    ['0', 0],
  ])('treats Retry-After %j as %i seconds (only delta-seconds digits count)', async (value, s) => {
    fetchMock.mockResolvedValueOnce(
      new Response(JSON.stringify({ error_code: 'RATE_LIMITED', message: 'slow' }), {
        status: 429,
        headers: { 'Content-Type': 'application/json', 'Retry-After': value },
      }),
    );
    await expect(apiFetch('/bookings', { method: 'POST', body: {} })).rejects.toMatchObject({
      retryAfterSeconds: s,
    });
  });

  it('reads X-Request-ID into ApiError.requestId', async () => {
    fetchMock.mockResolvedValueOnce(
      new Response(JSON.stringify({ error_code: 'SERVER_ERROR', message: 'x' }), {
        status: 500,
        headers: { 'X-Request-ID': '1234567890abcdef' },
      }),
    );
    await expect(apiFetch('/me')).rejects.toMatchObject({ requestId: '1234567890abcdef' });
  });

  it('maps nginx 413 HTML to PAYLOAD_TOO_LARGE', async () => {
    fetchMock.mockResolvedValueOnce(new Response('<html>413</html>', { status: 413 }));
    await expect(
      apiFetch('/me/onboarding', { method: 'POST', body: new FormData() }),
    ).rejects.toMatchObject({
      code: 'PAYLOAD_TOO_LARGE',
    });
  });

  describe('timeouts', () => {
    it('uses 20 s for JSON and 60 s for uploads and maps expiry to TIMEOUT', async () => {
      const spy = vi.spyOn(AbortSignal, 'timeout');
      fetchMock.mockImplementation(() => Promise.resolve(jsonResponse({})));
      await apiFetch('/me');
      await apiFetch('/me/onboarding', { method: 'POST', body: new FormData() });
      expect(spy.mock.calls.map(([ms]) => ms)).toEqual([20_000, 60_000]);

      spy.mockImplementation(() =>
        AbortSignal.abort(new DOMException('timed out', 'TimeoutError')),
      );
      fetchMock.mockImplementationOnce((_url, init) =>
        Promise.reject(new Error(String((init?.signal?.reason as Error).name))),
      );
      await expect(apiFetch('/slots')).rejects.toMatchObject({ code: 'TIMEOUT', status: 0 });
    });
  });
});
