import { env } from '@/lib/env';
import type { ApiErrorCode } from './types';

/** Window event fired when any request (except opted-out ones) gets a 401. */
export const SESSION_EXPIRED_EVENT = 'au:session-expired';

/** Window event fired on 403 FORBIDDEN, FORBIDDEN_ROLE and ACCOUNT_UNVERIFIED (detail: the ApiError). */
export const ACCESS_DENIED_EVENT = 'au:access-denied';

/** Timeouts: 20 s for JSON requests, 60 s for uploads (FormData / Blob bodies). */
export const JSON_TIMEOUT_MS = 20_000;
export const UPLOAD_TIMEOUT_MS = 60_000;
/** Seconds to wait after a 429 when the response has no usable Retry-After header. */
export const DEFAULT_RETRY_AFTER_SECONDS = 5;

/** Extra details an error response can carry. */
export interface ApiErrorExtras {
  /** `X-Request-ID` response header (#6); shown as "Reference: <8 chars>" on generic 5xx messages. */
  requestId?: string;
  /** 429 only: seconds from `Retry-After` (default 5). */
  retryAfterSeconds?: number;
}

/** Error thrown by `apiFetch` for every non-2xx response, timeouts and network failures. */
export class ApiError extends Error {
  readonly status: number;
  readonly code: ApiErrorCode;
  readonly details: unknown;
  readonly requestId: string | undefined;
  readonly retryAfterSeconds: number | undefined;

  constructor(
    status: number,
    code: ApiErrorCode,
    message: string,
    details?: unknown,
    extras: ApiErrorExtras = {},
  ) {
    super(message);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.details = details;
    this.requestId = extras.requestId;
    this.retryAfterSeconds = extras.retryAfterSeconds;
  }
}

export function isApiError(error: unknown, code?: ApiErrorCode): error is ApiError {
  return error instanceof ApiError && (code === undefined || error.code === code);
}

export type QueryValue = string | number | boolean | null | undefined;
export type QueryParams = Record<string, QueryValue | readonly (string | number)[]>;

export interface ApiFetchOptions extends Omit<RequestInit, 'body' | 'method'> {
  method?: 'GET' | 'POST' | 'PATCH' | 'PUT' | 'DELETE';
  /** Plain objects are sent as JSON. FormData / Blob / string are sent as-is. */
  body?: unknown;
  /** Appended as a query string; null/undefined values are skipped. */
  query?: QueryParams;
  /** Don't fire the session-expired event on 401 (used by `GET /me`). */
  silent401?: boolean;
  /** Override the timeout (default 20 s, or 60 s when the body is FormData / Blob). */
  timeoutMs?: number;
}

/** Full URL for an API path: `apiUrl('/slots', { sport_id: 1 })` → `/api/v1/slots?sport_id=1`. */
export function apiUrl(path: string, query?: QueryParams): string {
  const url = `${env.apiBaseUrl}${path.startsWith('/') ? path : `/${path}`}`;
  if (!query) return url;
  const params = new URLSearchParams();
  for (const [key, value] of Object.entries(query)) {
    if (value === null || value === undefined || value === '') continue;
    if (Array.isArray(value)) {
      for (const item of value as readonly (string | number)[]) params.append(key, String(item));
    } else {
      params.append(key, String(value));
    }
  }
  const qs = params.toString();
  return qs ? `${url}?${qs}` : url;
}

/**
 * Read a cookie value (the CSRF token cookie is deliberately not HttpOnly). A value with broken
 * percent-encoding is returned as-is rather than throwing.
 */
export function readCookie(name: string): string | null {
  if (typeof document === 'undefined') return null;
  const prefix = `${name}=`;
  for (const part of document.cookie.split(';')) {
    const trimmed = part.trim();
    if (!trimmed.startsWith(prefix)) continue;
    const raw = trimmed.slice(prefix.length);
    try {
      return decodeURIComponent(raw);
    } catch {
      return raw;
    }
  }
  return null;
}

/** Visible ASCII only: anything else cannot go in a header (and is never a token we issued). */
const HEADER_SAFE = /^[\x21-\x7e]+$/;

const SAFE_METHODS = new Set(['GET', 'HEAD', 'OPTIONS']);

function isPlainBody(body: unknown): boolean {
  return (
    body !== undefined &&
    body !== null &&
    !(body instanceof FormData) &&
    !(body instanceof Blob) &&
    !(body instanceof URLSearchParams) &&
    !(body instanceof ArrayBuffer) &&
    typeof body !== 'string'
  );
}

function fallbackCode(status: number): ApiErrorCode {
  if (status === 401) return 'UNAUTHENTICATED';
  if (status === 403) return 'FORBIDDEN';
  if (status === 404) return 'NOT_FOUND';
  if (status === 405) return 'METHOD_NOT_ALLOWED';
  if (status === 413) return 'PAYLOAD_TOO_LARGE'; // nginx's HTML 413
  if (status === 422) return 'VALIDATION_ERROR';
  if (status === 429) return 'RATE_LIMITED';
  if (status === 503) return 'SERVICE_UNAVAILABLE';
  if (status >= 500) return 'SERVER_ERROR';
  return 'UNKNOWN_ERROR';
}

const FALLBACK_MESSAGE = 'Something went wrong. Please try again.';

/** Turn an error response into an ApiError. Handles the docs' envelope and FastAPI's `detail`. */
export async function parseErrorResponse(response: Response): Promise<ApiError> {
  const { status } = response;
  const extras: ApiErrorExtras = {};
  const headerId = response.headers.get('X-Request-ID');
  if (headerId) extras.requestId = headerId;
  if (status === 429)
    extras.retryAfterSeconds = parseRetryAfter(response.headers.get('Retry-After'));
  let payload: unknown = null;
  const text = await response.text().catch(() => '');
  if (text) {
    try {
      payload = JSON.parse(text) as unknown;
    } catch {
      payload = null;
    }
  }

  if (payload && typeof payload === 'object') {
    const body = payload as Record<string, unknown>;
    // Documented envelope: { error_code, message, details? }
    if (typeof body.error_code === 'string') {
      const { error_code, message, details, request_id, ...rest } = body;
      if (!extras.requestId && typeof request_id === 'string') extras.requestId = request_id;
      return new ApiError(
        status,
        error_code,
        typeof message === 'string' && message ? message : FALLBACK_MESSAGE,
        details ?? (Object.keys(rest).length ? rest : undefined),
        extras,
      );
    }
    // FastAPI defaults: { detail: "..." } or 422 { detail: [{ loc, msg, type }] }
    if ('detail' in body) {
      const { detail } = body;
      if (Array.isArray(detail)) {
        return new ApiError(
          status,
          'VALIDATION_ERROR',
          'Some details are not valid.',
          detail,
          extras,
        );
      }
      if (typeof detail === 'string') {
        return new ApiError(status, fallbackCode(status), detail, undefined, extras);
      }
    }
  }

  return new ApiError(status, fallbackCode(status), FALLBACK_MESSAGE, undefined, extras);
}

/**
 * `Retry-After` in whole seconds (delta-seconds digits only; the HTTP-date form is not used by our
 * API). A missing, blank or otherwise unusable value (hex, exponent, negative) means 5 s.
 */
function parseRetryAfter(value: string | null): number {
  const trimmed = value?.trim() ?? '';
  return /^\d+$/.test(trimmed) ? Number(trimmed) : DEFAULT_RETRY_AFTER_SECONDS;
}

/** One in-flight `GET /me` shared by every request that needs a fresh CSRF cookie. */
let csrfRefresh: Promise<void> | null = null;

function refreshCsrfCookie(): Promise<void> {
  // #27 re-issues a missing csrf_token cookie on GET /me.
  csrfRefresh ??= fetch(apiUrl('/me'), {
    credentials: 'include',
    headers: { Accept: 'application/json' },
    signal: AbortSignal.timeout(JSON_TIMEOUT_MS),
  })
    .then(() => undefined)
    .catch(() => undefined)
    .finally(() => {
      csrfRefresh = null;
    });
  return csrfRefresh;
}

function isUpload(body: unknown): boolean {
  return body instanceof FormData || body instanceof Blob;
}

/** Skipped for /auth/*: a 401 there (bad Google token) is not an expired session. */
function firesSessionEvents(path: string): boolean {
  return !path.startsWith('/auth/');
}

/**
 * The one shared fetch wrapper (docs: coding-standards.md).
 * - Prefixes `VITE_API_BASE_URL` (default `/api/v1`), sends cookies (`credentials: 'include'`).
 * - JSON in/out; FormData passes through for uploads.
 * - Adds `X-CSRF-Token` from the `csrf_token` cookie on every non-GET request. On
 *   `403 CSRF_FAILED` it refetches `GET /me` (re-issues the cookie) and retries once.
 * - Times out after 20 s (60 s for uploads) with `ApiError('TIMEOUT')`.
 * - Throws `ApiError { status, code, message, details, requestId }` for any non-2xx.
 * - Fires `SESSION_EXPIRED_EVENT` on 401 and `ACCESS_DENIED_EVENT` on the 403 codes that
 *   need the session to react (FORBIDDEN, FORBIDDEN_ROLE, ACCOUNT_UNVERIFIED).
 */
export async function apiFetch<T>(path: string, options: ApiFetchOptions = {}): Promise<T> {
  const {
    method = 'GET',
    body,
    query,
    silent401 = false,
    timeoutMs,
    headers,
    signal,
    ...init
  } = options;
  const baseHeaders = new Headers(headers);
  if (!baseHeaders.has('Accept')) baseHeaders.set('Accept', 'application/json');

  let requestBody: BodyInit | undefined;
  if (isPlainBody(body)) {
    baseHeaders.set('Content-Type', 'application/json');
    requestBody = JSON.stringify(body);
  } else if (body !== undefined && body !== null) {
    requestBody = body as BodyInit;
  }

  const limit = timeoutMs ?? (isUpload(body) ? UPLOAD_TIMEOUT_MS : JSON_TIMEOUT_MS);

  async function send(): Promise<Response> {
    const finalHeaders = new Headers(baseHeaders);
    if (!SAFE_METHODS.has(method)) {
      const csrf = readCookie('csrf_token');
      // A malformed cookie is left out; the API then answers 403 CSRF_FAILED (handled below).
      if (csrf && HEADER_SAFE.test(csrf)) finalHeaders.set('X-CSRF-Token', csrf);
    }
    const timeout = AbortSignal.timeout(limit);
    try {
      return await fetch(apiUrl(path, query), {
        ...init,
        method,
        headers: finalHeaders,
        body: requestBody,
        credentials: 'include',
        signal: signal ? AbortSignal.any([signal, timeout]) : timeout,
      });
    } catch (error) {
      if (timeout.aborted && !signal?.aborted) {
        throw new ApiError(
          0,
          'TIMEOUT',
          'This is taking too long. Check your connection and try again.',
        );
      }
      if (error instanceof DOMException && error.name === 'AbortError') throw error;
      throw new ApiError(
        0,
        'NETWORK_ERROR',
        "We couldn't reach the server. Check your connection and try again.",
      );
    }
  }

  let response = await send();
  let apiError: ApiError | null = null;

  if (!response.ok) {
    apiError = await parseErrorResponse(response);
    // Only a 403: the CSRF check refuses a request before any route runs, so resending it can't
    // apply it twice. Any other status may come after the server has already acted.
    if (apiError.status === 403 && apiError.code === 'CSRF_FAILED' && !SAFE_METHODS.has(method)) {
      await refreshCsrfCookie();
      response = await send(); // once; nothing else is retried automatically
      apiError = response.ok ? null : await parseErrorResponse(response);
    }
  }

  if (apiError) {
    notifySession(apiError, path, silent401);
    throw apiError;
  }

  if (response.status === 204) return undefined as T;
  const text = await response.text();
  if (!text) return undefined as T;
  const contentType = response.headers.get('Content-Type') ?? '';
  return (contentType.includes('json') ? JSON.parse(text) : text) as T;
}

const ACCESS_DENIED_CODES = new Set<string>(['FORBIDDEN', 'FORBIDDEN_ROLE', 'ACCOUNT_UNVERIFIED']);

function notifySession(error: ApiError, path: string, silent401: boolean): void {
  if (typeof window === 'undefined' || !firesSessionEvents(path)) return;
  if (error.status === 401 && !silent401) {
    window.dispatchEvent(new CustomEvent(SESSION_EXPIRED_EVENT, { detail: error }));
  } else if (error.status === 403 && ACCESS_DENIED_CODES.has(error.code)) {
    window.dispatchEvent(new CustomEvent(ACCESS_DENIED_EVENT, { detail: error }));
  }
}
