import { describe, expect, it } from 'vitest';
import { loginPathFor, safeNextPath } from './next';

describe('safeNextPath', () => {
  it.each([
    '/book',
    '/book?sport=1&venue=2&start=2026-12-12T18%3A00%3A00%2B05%3A30',
    '/invite/abc123',
    '/admin/users#top',
  ])('keeps the same-origin path %s', (path) => {
    expect(safeNextPath(path)).toBe(path);
  });

  it.each([
    '//evil.example',
    'https://evil.example',
    'http://evil.example/book',
    'javascript:alert(1)',
    '/\\evil.example',
    '\\\\evil.example',
    '/\t/evil.example',
    '/ /evil.example',
    'book',
    '',
    '/login',
    '/login?next=/book',
  ])('ignores %j', (value) => {
    expect(safeNextPath(value)).toBeNull();
  });

  it.each([
    // schemes, any case, with or without slashes
    'JaVaScRiPt:alert(1)',
    ' javascript:alert(1)',
    'data:text/html,<script>alert(1)</script>',
    'vbscript:msgbox(1)',
    'https:evil.example',
    'https:/evil.example',
    'http:\\\\evil.example',
    'mailto:x@evil.example',
    // protocol-relative, however it is spelled
    '///evil.example',
    '//evil.example/book',
    '/\\/evil.example',
    '\\/evil.example',
    '/\\\\evil.example',
    // encoded slashes that the query string already decoded once
    decodeURIComponent('%2F%2Fevil.example'),
    decodeURIComponent('%2F%5Cevil.example'),
    // double-encoded: no leading slash after one decode
    decodeURIComponent('%252F%252Fevil.example'),
    // control characters and whitespace (browsers strip them before parsing)
    '/\u0000/evil.example',
    '/\n/evil.example',
    '/\r//evil.example',
    '\t//evil.example',
    '/book\u007f',
    // full-width solidus is not a leading slash
    '\uff0f\uff0fevil.example',
  ])('ignores the attack %j', (value) => {
    expect(safeNextPath(value)).toBeNull();
  });

  it.each([
    '/.//evil.example',
    '/./\u002f/evil.example',
    '/x/..//evil.example',
    '/%2e//evil.example',
  ])('ignores %j: dot segments normalise to the protocol-relative //evil.example', (value) => {
    expect(safeNextPath(value)).toBeNull();
  });

  it.each([
    '/%2F%2Fevil.example', // still encoded inside one path segment: stays on this origin
    '/%5Cevil.example',
    '/\u2215\u2215evil.example', // division slash is not a slash
    '/\uff0f/evil.example',
    '/LOGIN', // case-variant of /login: the login route then sends a signed-in user home
    '/book?next=//evil.example',
  ])('keeps %j, which resolves on this origin', (value) => {
    expect(safeNextPath(value)).toBe(value);
    expect(new URL(value, 'https://app.invalid').origin).toBe('https://app.invalid');
  });

  it('keeps a very long same-origin path', () => {
    const long = `/book?q=${'a'.repeat(10_000)}`;
    expect(safeNextPath(long)).toBe(long);
  });

  it('ignores missing values', () => {
    expect(safeNextPath(null)).toBeNull();
    expect(safeNextPath(undefined)).toBeNull();
  });
});

describe('loginPathFor', () => {
  it('encodes the page the user wanted', () => {
    expect(loginPathFor('/book?sport=1&venue=2')).toBe(
      '/login?next=%2Fbook%3Fsport%3D1%26venue%3D2',
    );
  });
  it('is plain /login for the root or an unsafe path', () => {
    expect(loginPathFor('/')).toBe('/login');
    expect(loginPathFor('//evil.example')).toBe('/login');
  });
});
