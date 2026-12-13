/**
 * How often everyone renews their ID check (ADR-012), for student copy. The period is the
 * `verification_validity_months` Booking rule (a whole number from 1 to 60, 6 by default) that
 * `GET /me` sends in `settings`.
 */
export const DEFAULT_RENEWAL_MONTHS = 6;

/** The configured period, or 6 when it is missing or not a whole number from 1 to 60. */
export function renewalMonths(value: unknown): number {
  return typeof value === 'number' && Number.isInteger(value) && value >= 1 && value <= 60
    ? value
    : DEFAULT_RENEWAL_MONTHS;
}

/** "every 6 months" / "every 1 month". */
export function renewalEvery(value: unknown): string {
  const months = renewalMonths(value);
  return `every ${months} ${months === 1 ? 'month' : 'months'}`;
}
