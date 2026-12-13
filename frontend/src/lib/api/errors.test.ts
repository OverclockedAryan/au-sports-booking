import { describe, expect, it } from 'vitest';
import doc from '../../../../docs/04-engineering/error-handling.md?raw';
import { ApiError } from './client';
import { getErrorMessage, messageForCode, type ErrorContext } from './errors';
import type { KnownApiErrorCode } from './types';

/** Codes listed as `- \`401 CODE\`` bullets in error-handling.md. */
const documentedCodes = [...doc.matchAll(/^- `\d{3} ([A-Z_]+)`/gm)].map((m) => m[1]);

/** Rows of the "UI Copy for Errors" table: code, qualifier, first quoted sentence. */
const copyRows = [...doc.matchAll(/^\| `([A-Z_]+)`(?: \(([^)]+)\))? \| "([^"]+)"/gm)].map((m) => ({
  code: m[1] as KnownApiErrorCode,
  qualifier: m[2],
  sentence: m[3],
}));

const CONTEXTS: Record<string, ErrorContext> = {
  'undo no-show': { context: 'undoNoShow' },
  'saving a block': { context: 'blockSave' },
};

describe('error copy vs error-handling.md', () => {
  it('parses the doc', () => {
    expect(documentedCodes.length).toBeGreaterThan(25);
    expect(copyRows.length).toBeGreaterThanOrEqual(15);
  });

  it.each(copyRows.map((r) => [`${r.code} ${r.qualifier ?? ''}`.trim(), r] as const))(
    'messageForCode matches the table row for %s',
    (_name, row) => {
      const ctx =
        row.code === 'NO_SHOW_TOO_EARLY'
          ? { noShowFrom: '5:10 PM', noShowAfterMins: 10 }
          : (CONTEXTS[row.qualifier ?? ''] ?? {});
      const expected =
        row.code === 'NO_SHOW_TOO_EARLY'
          ? 'You can mark a no-show from 5:10 PM, 10 minutes after the start.'
          : row.sentence;
      expect(messageForCode(row.code, ctx)).toBe(expected);
    },
  );

  it.each(documentedCodes)('%s has a sentence (never the raw code)', (code) => {
    const message = messageForCode(code as KnownApiErrorCode);
    expect(message).not.toBe(messageForCode('UNKNOWN_ERROR'));
    expect(message).not.toContain(code);
  });

  it('the backend enum, doc and TS agree (no retired codes)', () => {
    for (const old of ['ALREADY_IN_SLOT', 'STAFF_EXISTS', 'NO_SHOW_UNDO_CLOSED']) {
      expect(documentedCodes).not.toContain(old);
    }
    expect(documentedCodes).toContain('ALREADY_BOOKED_THIS_SLOT');
  });
});

describe('messageForCode contexts', () => {
  it('adds the block reason to SLOT_UNAVAILABLE', () => {
    expect(messageForCode('SLOT_UNAVAILABLE', { blockReason: 'Tournament' })).toBe(
      'This time is closed now. Tournament',
    );
  });
  it('uses the real time and no_show_after_mins', () => {
    expect(messageForCode('NO_SHOW_TOO_EARLY', { noShowFrom: '6:05 PM', noShowAfterMins: 5 })).toBe(
      'You can mark a no-show from 6:05 PM, 5 minutes after the start.',
    );
  });
});

describe('getErrorMessage', () => {
  it('prefers the client sentence for known codes and the server message for unknown ones', () => {
    expect(getErrorMessage(new ApiError(409, 'SLOT_FULL', 'server words'))).toBe(
      'Sorry, that spot just went.',
    );
    expect(getErrorMessage(new ApiError(400, 'BRAND_NEW_CODE', 'server words'))).toBe(
      'server words',
    );
  });
  it('ends generic 5xx messages with the first 8 characters of the request id', () => {
    const error = new ApiError(500, 'SERVER_ERROR', 'x', undefined, {
      requestId: 'abcdef0123456789',
    });
    expect(getErrorMessage(error)).toBe(
      'Something went wrong on our side. Please try again. Reference: abcdef01',
    );
    const other = new ApiError(404, 'NOT_FOUND', 'x', undefined, { requestId: 'abcdef0123456789' });
    expect(getErrorMessage(other)).not.toContain('Reference');
  });
  it('has copy for client-side TIMEOUT', () => {
    expect(getErrorMessage(new ApiError(0, 'TIMEOUT', ''))).toBe(
      'This is taking too long. Check your connection and try again.',
    );
  });
});
