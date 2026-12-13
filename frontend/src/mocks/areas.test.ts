import type { RequestHandler } from 'msw';
import { describe, expect, it } from 'vitest';
import { MOCK_AREAS, parseMockAreas } from '@/lib/env';
import { areaForPath, filterHandlersByAreas, relativeApiPath } from './areas';
import { handlers, handlersForAreas } from './handlers';

describe('areaForPath', () => {
  it.each([
    ['/auth/google', 'auth'],
    ['/auth/logout', 'auth'],
    ['/me', 'auth'],
    ['/programs', 'onboarding'],
    ['/me/onboarding', 'onboarding'],
    ['/sports', 'booking'],
    ['/slots', 'booking'],
    ['/bookings', 'booking'],
    ['/bookings/:id/cancel', 'myBookings'],
    ['/me/bookings', 'myBookings'],
    ['/me/quota/today', 'myBookings'],
    ['/admin/home', 'staffToday'],
    ['/admin/bookings/today', 'staffToday'],
    ['/admin/bookings/roster', 'staffToday'],
    ['/admin/bookings/:id/override', 'staffToday'],
    ['/admin/users', 'idChecks'],
    ['/admin/users/:id', 'idChecks'],
    ['/admin/users/:id/status', 'idChecks'],
    ['/admin/users/:id/id-card/:side', 'idChecks'],
    // Built (#41): goes to the real API together with the list it approves from.
    ['/admin/users/bulk-approve', 'idChecks'],
    // Not built yet (#42, #44): their own area, so idChecks can use the real API.
    ['/admin/users/:id/verification', 'idCheckTools'],
    ['/admin/users/:id/id-card', 'idCheckTools'],
    ['/admin/blocks/preview', 'staffSetup'],
    ['/admin/sports/:id', 'staffSetup'],
    ['/admin/venues', 'staffSetup'],
    ['/admin/programs/:id', 'staffSetup'],
    ['/admin/staff', 'staffSetup'],
    ['/admin/settings', 'staffSetup'],
    ['/admin/bookings/history', 'staffReports'],
    ['/admin/analytics', 'staffReports'],
    ['/admin/audit-logs', 'staffReports'],
    ['/admin/email-outbox/:id', 'staffReports'],
  ])('%s belongs to %s', (path, area) => {
    expect(areaForPath(path)).toBe(area);
  });

  it('returns null for unknown paths', () => {
    expect(areaForPath('/nope')).toBeNull();
  });
});

describe('parseMockAreas', () => {
  it('treats unset as all areas, empty as none, and ignores unknown names', () => {
    expect(parseMockAreas(undefined)).toEqual(MOCK_AREAS);
    expect(parseMockAreas('')).toEqual([]);
    expect(parseMockAreas(' staffSetup , bogus ')).toEqual(['staffSetup']);
  });

  it.each([
    ['whitespace only', '   ', []],
    ['commas only', ',,, ,', []],
    ['duplicates collapse', 'auth,auth, auth', ['auth']],
    ['order follows MOCK_AREAS', 'staffReports,auth', ['auth', 'staffReports']],
    ['names are case-sensitive', 'Auth,BOOKING,staffsetup', []],
    ['other separators are not split', 'auth;booking auth|booking', []],
    ['newlines and tabs inside a name', 'auth\nbooking,\tbooking\t', ['booking']],
    ['wildcards are not areas', '*,all,true', []],
    ['prototype keys', '__proto__,constructor,toString,hasOwnProperty', []],
    ['quotes are not stripped here', '"auth",\'booking\'', []],
    ['unicode look-alikes', 'аuth,bookіng', []], // Cyrillic а and і
    ['a very long junk value', 'x'.repeat(100_000) + ',auth', ['auth']],
  ])('%s', (_name, raw, expected) => {
    expect(parseMockAreas(raw)).toEqual(expected);
  });
});

describe('areaForPath with near-miss paths', () => {
  it.each([
    '/me/',
    '/meeting',
    '/sportsX',
    '/slots/../admin/settings',
    '/admin/users-export',
    '/admin/settings/extra',
    '/admin/bookings/history/extra',
    '/admin',
    '',
    '/',
    '/AUTH/google',
  ])('%j belongs to no area', (path) => {
    expect(areaForPath(path)).toBeNull();
  });

  it('a query string is not part of the path the handlers are matched on', () => {
    expect(areaForPath('/slots?sport_id=1')).toBeNull();
    expect(areaForPath('/slots')).toBe('booking');
  });
});

describe('relativeApiPath', () => {
  it.each([
    ['*/api/v1/slots', '/slots'],
    ['/api/v1/admin/users/:id', '/admin/users/:id'],
    ['/api/v1', '/'],
    ['/assets/app.js', null],
    ['/api/v10/slots', '0/slots'],
  ])('%s → %s', (full, relative) => {
    expect(relativeApiPath(full)).toBe(relative);
  });
});

describe('filterHandlersByAreas', () => {
  const paths = (list: readonly RequestHandler[]) =>
    list.map(
      (h) =>
        `${(h.info as unknown as { method: string }).method} ${(h.info as unknown as { path: string }).path}`,
    );

  it('keeps only the handlers of the listed areas and drops the 501 catch-all', () => {
    const kept = paths(filterHandlersByAreas(handlers, ['staffSetup']));
    expect(kept.length).toBeGreaterThan(5);
    expect(kept.every((p) => p.includes('/admin/'))).toBe(true);
    expect(kept.some((p) => p.endsWith('/admin/blocks'))).toBe(true);
    expect(kept.some((p) => p.endsWith('/slots'))).toBe(false);
    expect(kept.some((p) => p.endsWith('/*'))).toBe(false);
  });

  it('idChecks keeps the built ID-check handlers; the unbuilt ones are only in idCheckTools', () => {
    const checks = paths(filterHandlersByAreas(handlers, ['idChecks']));
    const tools = paths(filterHandlersByAreas(handlers, ['idCheckTools']));
    expect(checks.some((p) => p.startsWith('GET ') && p.endsWith('/admin/users'))).toBe(true);
    expect(checks.some((p) => p.endsWith('/admin/users/:id/status'))).toBe(true);
    // Bulk approve (#41) is built: with idChecks off it reaches the real API, never the mock.
    expect(
      checks.some((p) => p.startsWith('POST ') && p.endsWith('/admin/users/bulk-approve')),
    ).toBe(true);
    expect(checks.some((p) => /verification|DELETE/.test(p))).toBe(false);
    expect(tools.map((p) => p.replace(/^.*\/api\/v1/, '')).sort()).toEqual([
      '/admin/users/:id/id-card',
      '/admin/users/:id/verification',
    ]);
  });

  it('serves every area handler when all areas are listed, and nothing for an empty list', () => {
    expect(filterHandlersByAreas(handlers, MOCK_AREAS).length).toBeGreaterThan(30);
    expect(filterHandlersByAreas(handlers, [])).toEqual([]);
    expect(handlersForAreas([]).length).toBe(1); // just the latency pass-through
  });
});
