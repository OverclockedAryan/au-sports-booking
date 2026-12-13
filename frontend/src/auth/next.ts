/**
 * The `?next=` return path on /login (pages.md: a signed-out friend signs in first and comes back
 * to the same link). Only a same-origin relative path is used; anything else is ignored so the
 * sign-in page can't be turned into an open redirect.
 */
export function safeNextPath(raw: string | null | undefined): string | null {
  if (typeof raw !== 'string' || raw === '') return null;
  // Must start with a single "/" ("//host" is protocol-relative; "/\host" is read the same way by
  // browsers). No control characters or whitespace (they are stripped before URL parsing).
  if (!raw.startsWith('/') || raw.startsWith('//') || raw.startsWith('/\\')) return null;
  // eslint-disable-next-line no-control-regex
  if (/[\u0000-\u0020\u007f\\]/.test(raw)) return null;
  // Belt and braces: resolving against a throwaway origin must stay on that origin, and the
  // browser's dot-segment normalisation must not turn it into "//host" ("/.//evil.example").
  try {
    const base = 'https://app.invalid';
    const url = new URL(raw, base);
    if (url.origin !== base || url.pathname.startsWith('//')) return null;
  } catch {
    return null;
  }
  // Never bounce back into the sign-in page itself.
  if (raw === '/login' || raw.startsWith('/login?') || raw.startsWith('/login/')) return null;
  return raw;
}

/** `/login?next=<path>` for a guard that sends a signed-out user to sign in first. */
export function loginPathFor(path: string): string {
  const next = safeNextPath(path);
  return next && next !== '/' ? `/login?next=${encodeURIComponent(next)}` : '/login';
}
