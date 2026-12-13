import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { ApiError, apiFetch, apiUrl, parseErrorResponse, readCookie } from './client';

const sources = import.meta.glob<string>('/src/**/*.{ts,tsx}', {
  query: '?raw',
  import: 'default',
  eager: true,
});

function setCookie(raw: string) {
  document.cookie = raw;
}
function clearCookies() {
  for (const part of document.cookie.split(';')) {
    const name = part.split('=')[0]?.trim();
    if (name) document.cookie = `${name}=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/`;
  }
}

const json = (body: unknown, status = 200, headers: Record<string, string> = {}) =>
  new Response(JSON.stringify(body), {
    status,
    headers: { 'Content-Type': 'application/json', ...headers },
  });

describe('CSRF header on every mutation', () => {
  const fetchMock = vi.fn<typeof fetch>();
  beforeEach(() => {
    vi.stubGlobal('fetch', fetchMock);
    fetchMock.mockImplementation(() => Promise.resolve(new Response(null, { status: 204 })));
    setCookie('csrf_token=tok-123; path=/');
  });
  afterEach(() => {
    fetchMock.mockReset();
    clearCookies();
  });

  const header = (i = 0) => new Headers(fetchMock.mock.calls[i][1]?.headers).get('X-CSRF-Token');

  it.each(['POST', 'PATCH', 'PUT', 'DELETE'] as const)('%s sends X-CSRF-Token', async (method) => {
    await apiFetch('/x', { method });
    expect(header()).toBe('tok-123');
  });

  it('sends it for multipart uploads too, without forcing a JSON content type', async () => {
    const form = new FormData();
    form.append('front_image', new Blob(['x'], { type: 'image/webp' }), 'f.webp');
    await apiFetch('/me/onboarding', { method: 'POST', body: form });
    const init = fetchMock.mock.calls[0][1]!;
    expect(header()).toBe('tok-123');
    expect(new Headers(init.headers).has('Content-Type')).toBe(false);
    expect(init.body).toBe(form);
  });

  it('never sends the token on GET (it would leak into logs and caches for nothing)', async () => {
    await apiFetch('/me');
    expect(header()).toBeNull();
  });

  it('always uses the cookie value, never a caller-supplied header', async () => {
    await apiFetch('/x', { method: 'POST', headers: { 'X-CSRF-Token': 'forged' } });
    expect(header()).toBe('tok-123');
  });

  it('reads the right cookie when names share a suffix or the cookie is repeated', () => {
    clearCookies();
    setCookie('xcsrf_token=evil; path=/');
    setCookie('csrf_token=good; path=/');
    expect(readCookie('csrf_token')).toBe('good');
    expect(readCookie('csrf')).toBeNull();
    setCookie('csrf_token=a%20b%3D; path=/');
    expect(readCookie('csrf_token')).toBe('a b=');
  });

  it('does not crash every mutation when the cookie holds malformed percent-encoding', async () => {
    clearCookies();
    setCookie('csrf_token=%E0%A4%A; path=/');
    await expect(apiFetch('/x', { method: 'POST' })).resolves.toBeUndefined();
    expect(header()).toBe('%E0%A4%A');
  });

  it('sends no header (and lets the server answer 403 CSRF_FAILED) when there is no cookie', async () => {
    clearCookies();
    await apiFetch('/x', { method: 'POST' });
    expect(header()).toBeNull();
  });

  it('no module other than the API client calls fetch() for a mutation', () => {
    const offenders = Object.entries(sources)
      .filter(([path]) => !path.endsWith('/lib/api/client.ts') && !/\.test\.tsx?$/.test(path))
      .filter(([path]) => !path.includes('/mocks/'))
      .filter(
        ([, code]) => /\bfetch\(/.test(code) && /method:\s*['"](POST|PATCH|PUT|DELETE)/.test(code),
      )
      .map(([path]) => path);
    expect(offenders).toEqual([]);
  });
});

describe('responses the client must survive', () => {
  const fetchMock = vi.fn<typeof fetch>();
  beforeEach(() => vi.stubGlobal('fetch', fetchMock));
  afterEach(() => fetchMock.mockReset());

  it('maps the documented 422 envelope (details.errors) without echoing input', async () => {
    fetchMock.mockResolvedValueOnce(
      json(
        {
          error_code: 'VALIDATION_ERROR',
          message: 'Some details are not valid.',
          details: { errors: [{ loc: ['body', 'admission_year'], msg: 'too small', type: 'x' }] },
        },
        422,
      ),
    );
    await expect(apiFetch('/x', { method: 'POST', body: {} })).rejects.toMatchObject({
      status: 422,
      code: 'VALIDATION_ERROR',
      details: { errors: [{ loc: ['body', 'admission_year'], msg: 'too small', type: 'x' }] },
    });
  });

  it('keeps request_id from a 500 and an unknown future code with its message', async () => {
    fetchMock.mockResolvedValueOnce(
      json(
        { error_code: 'SERVER_ERROR', message: 'Something went wrong.', request_id: 'req-9' },
        500,
      ),
    );
    await expect(apiFetch('/x')).rejects.toMatchObject({
      code: 'SERVER_ERROR',
      requestId: 'req-9',
    });
    fetchMock.mockResolvedValueOnce(json({ error_code: 'BRAND_NEW', message: 'New thing.' }, 409));
    await expect(apiFetch('/x')).rejects.toMatchObject({
      code: 'BRAND_NEW',
      message: 'New thing.',
    });
  });

  it.each([
    [429, '<html>429 Too Many Requests</html>', 'RATE_LIMITED'],
    [413, '<html>413 Request Entity Too Large</html>', 'PAYLOAD_TOO_LARGE'],
    [503, '', 'SERVICE_UNAVAILABLE'],
    [404, 'null', 'NOT_FOUND'],
    [403, '[]', 'FORBIDDEN'],
    [401, '{"error_code": 42}', 'UNAUTHENTICATED'],
    [400, '{"detail": {"nested": true}}', 'UNKNOWN_ERROR'],
  ])('a %s with body %s becomes %s', async (status, body, code) => {
    fetchMock.mockResolvedValueOnce(new Response(body || null, { status }));
    const error = await apiFetch('/x', { silent401: true }).catch((e: unknown) => e);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status, code });
  });

  it('uses the FastAPI string detail as the message', async () => {
    const error = await parseErrorResponse(json({ detail: 'Not Found' }, 404));
    expect(error).toMatchObject({ code: 'NOT_FOUND', message: 'Not Found' });
  });

  it('passes an aborted request through as AbortError (TanStack cancels), not NETWORK_ERROR', async () => {
    fetchMock.mockRejectedValueOnce(new DOMException('The operation was aborted.', 'AbortError'));
    await expect(apiFetch('/x')).rejects.toMatchObject({ name: 'AbortError' });
  });

  it('turns a timeout into NETWORK_ERROR with the connection sentence', async () => {
    fetchMock.mockRejectedValueOnce(new DOMException('Signal timed out.', 'TimeoutError'));
    await expect(apiFetch('/x')).rejects.toMatchObject({
      status: 0,
      code: 'NETWORK_ERROR',
      message: "We couldn't reach the server. Check your connection and try again.",
    });
  });

  it('returns text for non-JSON success bodies and undefined for an empty 200', async () => {
    fetchMock.mockResolvedValueOnce(
      new Response('a,b\n1,2', { headers: { 'Content-Type': 'text/csv' } }),
    );
    await expect(apiFetch('/x')).resolves.toBe('a,b\n1,2');
    fetchMock.mockResolvedValueOnce(new Response('', { status: 200 }));
    await expect(apiFetch('/x')).resolves.toBeUndefined();
  });
});

describe('apiUrl (query encoding)', () => {
  it('encodes reserved and unicode characters, so a search can never add parameters', () => {
    const url = apiUrl('/admin/users', { q: 'a&status=ALL#x', name: 'زينب 🏸', n: 0, b: false });
    const params = new URL(url, 'http://x').searchParams;
    expect(params.get('q')).toBe('a&status=ALL#x');
    expect(params.get('status')).toBeNull();
    expect(params.get('name')).toBe('زينب 🏸');
    expect(params.get('n')).toBe('0');
    expect(params.get('b')).toBe('false');
  });

  it('adds a leading slash and drops null/undefined/empty values', () => {
    expect(apiUrl('me')).toBe('/api/v1/me');
    expect(apiUrl('/x', { a: null, b: undefined, c: '' })).toBe('/api/v1/x');
    expect(apiUrl('/x', { ids: [] })).toBe('/api/v1/x');
  });
});
