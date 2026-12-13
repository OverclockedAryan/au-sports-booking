/** "Aarav Patel" → "AP" (avatar initials). */
export function initialsOf(name: string): string {
  const parts = name.trim().split(/\s+/).filter(Boolean);
  if (parts.length === 0) return '?';
  // First code point, not first UTF-16 unit: an emoji or other astral character stays whole.
  const initial = (part: string) => String.fromCodePoint(part.codePointAt(0)!);
  const first = initial(parts[0]);
  const last = parts.length > 1 ? initial(parts[parts.length - 1]) : '';
  return `${first}${last}`.toUpperCase();
}
