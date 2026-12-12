/**
 * Helpers for MSW handlers: URL patterns, the error envelope, auth/permission/CSRF guards.
 *
 *   http.get(api('/admin/staff'), () => {
 *     const user = requireStaff('manage_staff');
 *     if (user instanceof Response) return user;
 *     return HttpResponse.json(...);
 *   })
 */
import { HttpResponse } from 'msw';
import { rolePermissions, type Permission } from '@/auth/permissions';
import type { ApiErrorCode } from '@/lib/api/types';
import { isStaffRole } from '@/lib/api/types';
import { env } from '@/lib/env';
import { db, type DbUser } from './db';
import { getPersonaId, personaById } from './personas';

/** Base of the mocked API: `/api/v1` (same as the real client, from VITE_API_BASE_URL). */
export const API_BASE = env.apiBaseUrl;

/** MSW path for an API path, matching any origin: `api('/slots')` → `*` + `/api/v1/slots`. */
export function api(path: string): string {
  return /^https?:\/\//.test(API_BASE) ? `${API_BASE}${path}` : `*${API_BASE}${path}`;
}

export const MOCK_CSRF_TOKEN = 'mock-csrf-token';
/** ~300 ms like a real network; 0 in Vitest. */
export const MOCK_LATENCY_MS = import.meta.env.MODE === 'test' ? 0 : 300;

/** The documented error envelope: `{ error_code, message, details? }`. */
export function apiError(status: number, code: ApiErrorCode, message: string, details?: unknown) {
  return HttpResponse.json(
    { error_code: code, message, ...(details === undefined ? {} : { details }) },
    { status },
  );
}

/** One entry of a `422 VALIDATION_ERROR`'s `details.errors` (only `loc`, `msg`, `type`, as the API). */
export interface ValidationIssue {
  loc: (string | number)[];
  msg: string;
  type: string;
}

/** FastAPI's request validation failure in the documented envelope (error-handling.md). */
export function validationError(errors: ValidationIssue[]) {
  return apiError(422, 'VALIDATION_ERROR', 'Some details are not valid.', { errors });
}

/** The user for the active mock persona (null when "Signed out"). */
export function currentUser(): DbUser | null {
  const { userId } = personaById(getPersonaId());
  return userId ? (db.users.find((u) => u.id === userId) ?? null) : null;
}

export function requireUser(): DbUser | Response {
  return currentUser() ?? apiError(401, 'UNAUTHENTICATED', 'Please sign in.');
}

export function requireStudent(): DbUser | Response {
  const user = requireUser();
  if (user instanceof Response) return user;
  if (user.role !== 'student')
    return apiError(403, 'FORBIDDEN_ROLE', "You don't have permission to do this.");
  return user;
}

/**
 * Staff with (optionally) a permission constant (permissions.md §4), REVIEW_IDS following the
 * id_approver_roles setting. Anyone else gets `403 FORBIDDEN_ROLE`, like the real API.
 */
export function requireStaff(permission?: Permission): DbUser | Response {
  const user = requireUser();
  if (user instanceof Response) return user;
  // Students (non-staff) get the generic FORBIDDEN; a staff role lacking the permission gets FORBIDDEN_ROLE.
  if (!isStaffRole(user.role)) return apiError(403, 'FORBIDDEN', "You don't have access to this.");
  if (permission && !rolePermissions(user.role, db.settings.id_approver_roles).has(permission))
    return apiError(403, 'FORBIDDEN_ROLE', "You don't have permission to do this.");
  return user;
}

/** Double-submit CSRF check for mutations (mirrors the real API). Returns an error or null. */
export function checkCsrf(request: Request): Response | null {
  const token = request.headers.get('X-CSRF-Token');
  // With a real sign-in (auth area not mocked) the cookie holds the API's token, not ours.
  const matchesCookie = !!token && typeof document !== 'undefined' && readCsrfCookie() === token;
  return token === MOCK_CSRF_TOKEN || matchesCookie
    ? null
    : apiError(403, 'CSRF_FAILED', 'Missing or invalid CSRF token.');
}

/** The raw cookie value, as the real API compares it (no percent-decoding, so nothing throws). */
function readCsrfCookie(): string | null {
  const match = /(?:^|;\s*)csrf_token=([^;]*)/.exec(document.cookie);
  return match ? match[1] : null;
}

/** Make sure the (non-HttpOnly) csrf_token cookie exists, as the real login would set it. */
export function ensureMockCsrfCookie(): void {
  if (typeof document === 'undefined') return;
  if (!document.cookie.includes('csrf_token=')) {
    document.cookie = `csrf_token=${MOCK_CSRF_TOKEN}; path=/; SameSite=Lax`;
  }
}

export async function readJson<T>(request: Request): Promise<T> {
  try {
    return (await request.json()) as T;
  } catch {
    return {} as T;
  }
}

/** Slice an array into the API's Page shape. */
export function paginate<T>(items: T[], page = 1, pageSize = 25) {
  const start = (page - 1) * pageSize;
  return {
    items: items.slice(start, start + pageSize),
    total: items.length,
    page,
    page_size: pageSize,
  };
}
