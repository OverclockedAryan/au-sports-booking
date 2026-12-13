import { ApiError } from './client';
import type { KnownApiErrorCode } from './types';

/**
 * Plain-English messages per error code: the "UI Copy for Errors" table in
 * docs/04-engineering/error-handling.md. The UI never shows the raw error_code.
 * Codes the doc's table does not cover keep their own sentences below.
 */
const MESSAGES: Record<KnownApiErrorCode, string> = {
  UNAUTHENTICATED: 'Your session has ended. Please sign in again.',
  DOMAIN_RESTRICTED: 'Please use an @ahduni.edu.in Google account.',
  ACCOUNT_UNVERIFIED: 'Your ID needs to be approved before you can book.',
  CSRF_FAILED: 'Your session needs a refresh. Reload the page and try again.',
  FEATURE_DISABLED: 'This option is turned off by the sports office right now.',
  FORBIDDEN: "You don't have access to this page.",
  FORBIDDEN_ROLE: "You don't have access to this. Ask a Super admin if something needs fixing.",
  NOT_FOUND: "We couldn't find that. It may have been cancelled or removed.",
  INVALID_WINDOW: 'That time can no longer be booked.',
  // Also returned when staff cancelled or marked a no-show at the same moment (that change won).
  CANCELLATION_WINDOW_CLOSED:
    "You can't cancel this booking yourself any more. It may have started, or the sports office has already changed it.",
  // Also returned when a student's cancel or another staff member's change won the race.
  INVALID_OVERRIDE:
    'This booking has already changed — the student or another staff member may have just acted. Refresh to see the latest.',
  NO_SHOW_TOO_EARLY: "It's too early to mark a no-show for this game.",
  INVALID_SETTINGS: 'Some of these values are not valid. Check them and try again.',
  INVALID_ONBOARDING: 'Some of your details are missing or not valid.',
  // #148: only a typed verified_until before today or more than 10 years ahead (ADR-012).
  VERIFICATION_EXPIRY_REQUIRED: 'Pick an expiry date from today to 10 years ahead.',
  INVALID_BLOCK_RANGE: 'That repeat range is too long or matches no days.',
  INVALID_ID_CARD_FILE: 'Please upload a JPEG, PNG or WebP photo under 5 MB.',
  QUOTA_EXCEEDED: "You've used all your bookings for today.",
  ALREADY_BOOKED_THIS_SLOT: 'You already have a spot at this time.',
  SLOT_FULL: 'Sorry, that spot just went.',
  SLOT_UNAVAILABLE: 'This time is closed now.',
  SPORT_INACTIVE: 'This sport is closed. Open the sport first, then add or reopen its courts.',
  ALREADY_STAFF: 'This person is already on the staff list.',
  LAST_SUPER_ADMIN: "You can't remove the last Super admin. Make someone else a Super admin first.",
  INVALID_STATUS_TRANSITION: "This student's status has just changed. Refreshing the list.",
  ID_PHOTOS_CHANGED: 'This student has sent new photos since you opened them. Please look again.',
  DUPLICATE_RESOURCE: 'That name is already used. Pick a different name.',
  RATE_LIMITED: 'Too many tries. Please wait a few seconds and try again.',
  METHOD_NOT_ALLOWED: 'That action is not available. Please reload the page and try again.',
  VALIDATION_ERROR: 'Some details are not valid. Check them and try again.',
  SERVICE_UNAVAILABLE: 'The service is busy right now. Please try again in a moment.',
  SERVER_ERROR: 'Something went wrong on our side. Please try again.',
  TIMEOUT: 'This is taking too long. Check your connection and try again.',
  PAYLOAD_TOO_LARGE: 'That file is too large. Please upload a photo under 5 MB.',
  NETWORK_ERROR: "We couldn't reach the server. Check your connection and try again.",
  UNKNOWN_ERROR: 'Something went wrong. Please try again.',
};

/** Context variants where error-handling.md words the same code differently. */
export interface ErrorContext {
  /** `undoNoShow`: SLOT_FULL when undoing a no-show. `blockSave`: SLOT_UNAVAILABLE when saving a block. */
  context?: 'undoNoShow' | 'blockSave';
  /** SLOT_UNAVAILABLE: the block reason, when there is one. */
  blockReason?: string | null;
  /** NO_SHOW_TOO_EARLY: the formatted time from which a no-show is allowed (e.g. "5:10 PM"). */
  noShowFrom?: string;
  /** NO_SHOW_TOO_EARLY: the `no_show_after_mins` setting. */
  noShowAfterMins?: number;
}

/** Generic 5xx codes: the sentence ends with the request reference so staff can report it. */
const REFERENCE_CODES = new Set<string>(['SERVER_ERROR', 'SERVICE_UNAVAILABLE', 'UNKNOWN_ERROR']);

function isKnown(code: string): code is KnownApiErrorCode {
  return Object.hasOwn(MESSAGES, code);
}

/** The fixed plain-English message for a code (ignores the server's message). */
export function messageForCode(code: KnownApiErrorCode, ctx: ErrorContext = {}): string {
  if (code === 'SLOT_FULL' && ctx.context === 'undoNoShow') {
    return "That spot has been taken, so the no-show can't be undone.";
  }
  if (code === 'SLOT_UNAVAILABLE') {
    if (ctx.context === 'blockSave') {
      return 'This overlaps another block on the same court. Change the time or edit that block.';
    }
    if (ctx.blockReason) return `${MESSAGES.SLOT_UNAVAILABLE} ${ctx.blockReason}`;
  }
  if (code === 'NO_SHOW_TOO_EARLY' && ctx.noShowFrom && ctx.noShowAfterMins !== undefined) {
    const mins = ctx.noShowAfterMins;
    return `You can mark a no-show from ${ctx.noShowFrom}, ${mins} ${mins === 1 ? 'minute' : 'minutes'} after the start.`;
  }
  return MESSAGES[code] ?? MESSAGES.UNKNOWN_ERROR;
}

/**
 * Best user-facing message for any thrown value: the docs' copy for known codes (the client
 * sentence wins over the server's `message`), the server's message only for unknown codes.
 * Generic 5xx messages end with "Reference: <first 8 characters of the request id>".
 */
export function getErrorMessage(error: unknown, ctx?: ErrorContext): string {
  if (!(error instanceof ApiError)) return MESSAGES.UNKNOWN_ERROR;
  const known = isKnown(error.code);
  let message = known ? messageForCode(error.code, ctx) : error.message || MESSAGES.UNKNOWN_ERROR;
  if (error.requestId && (REFERENCE_CODES.has(error.code) || (!known && error.status >= 500))) {
    message += ` Reference: ${error.requestId.slice(0, 8)}`;
  }
  return message;
}
