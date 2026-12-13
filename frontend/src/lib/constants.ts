/** Students can undo a fresh booking for this long, even inside the cancel cutoff (business rule 6). */
export const SELF_CANCEL_GRACE_MINS = 3;

/** Polling intervals (ADR-007: polling, no websockets). */
export const POLL_SLOTS_MS = 15_000;
export const POLL_STAFF_LIVE_MS = 10_000;
export const POLL_STAFF_SUMMARY_MS = 30_000;

/** Only AU Google accounts can sign in. */
export const AU_EMAIL_DOMAIN = 'ahduni.edu.in';
