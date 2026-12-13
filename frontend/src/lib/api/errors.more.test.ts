import { describe, expect, it } from 'vitest';
import { ApiError } from './client';
import { getErrorMessage, messageForCode } from './errors';
import type { KnownApiErrorCode } from './types';

/**
 * docs/04-engineering/error-handling.md: "The UI never shows the raw error_code. It shows one plain
 * sentence that says what happened and what to do next." Every documented code has its own copy.
 */
const DOCUMENTED_CODES: KnownApiErrorCode[] = [
  'UNAUTHENTICATED',
  'DOMAIN_RESTRICTED',
  'ACCOUNT_UNVERIFIED',
  'CSRF_FAILED',
  'FEATURE_DISABLED',
  'FORBIDDEN',
  'FORBIDDEN_ROLE',
  'NOT_FOUND',
  'INVALID_WINDOW',
  'CANCELLATION_WINDOW_CLOSED',
  'INVALID_OVERRIDE',
  'NO_SHOW_TOO_EARLY',
  'INVALID_SETTINGS',
  'INVALID_ONBOARDING',
  'VERIFICATION_EXPIRY_REQUIRED',
  'INVALID_BLOCK_RANGE',
  'INVALID_ID_CARD_FILE',
  'QUOTA_EXCEEDED',
  'ALREADY_BOOKED_THIS_SLOT',
  'SLOT_FULL',
  'SLOT_UNAVAILABLE',
  'SPORT_INACTIVE',
  'ALREADY_STAFF',
  'LAST_SUPER_ADMIN',
  'INVALID_STATUS_TRANSITION',
  'DUPLICATE_RESOURCE',
  'RATE_LIMITED',
  'VALIDATION_ERROR',
  'SERVER_ERROR',
  'NETWORK_ERROR',
  'UNKNOWN_ERROR',
];

/** The exact sentences of the "UI Copy for Errors" table. */
const DOCS_TABLE: Partial<Record<KnownApiErrorCode, string>> = {
  SLOT_FULL: 'Sorry, that spot just went.',
  ALREADY_BOOKED_THIS_SLOT: 'You already have a spot at this time.',
  QUOTA_EXCEEDED: "You've used all your bookings for today.",
  SLOT_UNAVAILABLE: 'This time is closed now.',
  FORBIDDEN: "You don't have access to this page.",
  FORBIDDEN_ROLE: "You don't have access to this. Ask a Super admin if something needs fixing.",
  LAST_SUPER_ADMIN: "You can't remove the last Super admin. Make someone else a Super admin first.",
  INVALID_STATUS_TRANSITION: "This student's status has just changed. Refreshing the list.",
  ALREADY_STAFF: 'This person is already on the staff list.',
  DUPLICATE_RESOURCE: 'That name is already used. Pick a different name.',
  SPORT_INACTIVE: 'This sport is closed. Open the sport first, then add or reopen its courts.',
  NOT_FOUND: "We couldn't find that. It may have been cancelled or removed.",
  RATE_LIMITED: 'Too many tries. Please wait a few seconds and try again.',
  UNAUTHENTICATED: 'Your session has ended. Please sign in again.',
};

describe('messageForCode', () => {
  it.each(DOCUMENTED_CODES)('%s has its own plain sentence (never the raw code)', (code) => {
    const message = messageForCode(code);
    expect(message).toMatch(/^[A-Z].*[.!]$/);
    expect(message).not.toContain(code);
    expect(message).not.toMatch(/[A-Z]{2,}_[A-Z]{2,}/);
    if (code !== 'UNKNOWN_ERROR') expect(message).not.toBe(messageForCode('UNKNOWN_ERROR'));
  });

  it.each(Object.entries(DOCS_TABLE))('%s uses the copy from error-handling.md', (code, copy) => {
    expect(messageForCode(code as KnownApiErrorCode)).toBe(copy);
  });

  it('gives each documented code a different sentence', () => {
    const messages = DOCUMENTED_CODES.map((code) => messageForCode(code));
    expect(new Set(messages).size).toBe(messages.length);
  });
});

describe('getErrorMessage', () => {
  it('prefers the docs copy over whatever the server wrote for a known code', () => {
    const error = new ApiError(409, 'SLOT_FULL', 'IntegrityError uq_bookings_venue_start_spot');
    expect(getErrorMessage(error)).toBe('Sorry, that spot just went.');
  });

  it("falls back to the server's message for an unknown (newer) code", () => {
    const error = new ApiError(409, 'BRAND_NEW_CODE', 'Something new happened. Try again soon.');
    expect(getErrorMessage(error)).toBe('Something new happened. Try again soon.');
  });

  it('falls back to the generic sentence for an unknown code without a message', () => {
    expect(getErrorMessage(new ApiError(418, 'TEAPOT', ''))).toBe(
      'Something went wrong. Please try again.',
    );
  });

  it('never leaks a thrown non-API error (stack, TypeError text) to the screen', () => {
    expect(
      getErrorMessage(new TypeError("Cannot read properties of undefined (reading 'x')")),
    ).toBe('Something went wrong. Please try again.');
    expect(getErrorMessage('boom')).toBe('Something went wrong. Please try again.');
    expect(getErrorMessage(null)).toBe('Something went wrong. Please try again.');
    expect(getErrorMessage(undefined)).toBe('Something went wrong. Please try again.');
  });

  it('turns a network failure into the connection sentence', () => {
    const error = new ApiError(0, 'NETWORK_ERROR', 'TypeError: Failed to fetch');
    expect(getErrorMessage(error)).toBe(
      "We couldn't reach the server. Check your connection and try again.",
    );
  });
});
