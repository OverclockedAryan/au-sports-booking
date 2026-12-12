import { describe, expect, it } from 'vitest';
import { ApiError, parseErrorResponse } from '@/lib/api/client';
import { TOO_BIG_MESSAGE } from './imagePipeline';
import { CONNECTION_MESSAGE, mapSubmitError } from './submitErrors';

describe('mapSubmitError', () => {
  it('puts file errors on the tiles, on the side the server names', () => {
    expect(
      mapSubmitError(new ApiError(400, 'INVALID_ID_CARD_FILE', 'The back photo is not an image.')),
    ).toEqual({
      kind: 'photos',
      sides: ['back'],
      message: 'Please upload a JPEG, PNG or WebP photo under 5 MB.',
    });
    expect(mapSubmitError(new ApiError(400, 'INVALID_ID_CARD_FILE', 'bad'))).toMatchObject({
      kind: 'photos',
      sides: ['front', 'back'],
    });
    expect(mapSubmitError(new ApiError(413, 'PAYLOAD_TOO_LARGE', 'x'))).toMatchObject({
      kind: 'photos',
      sides: ['front', 'back'],
    });
  });

  it('sends INVALID_ONBOARDING back to step 1 with the server message', () => {
    expect(
      mapSubmitError(new ApiError(400, 'INVALID_ONBOARDING', 'Choose the year you joined AU.')),
    ).toEqual({ kind: 'details', message: 'Choose the year you joined AU.' });
  });

  it('treats a timeout or no network as a connection problem', () => {
    for (const code of ['TIMEOUT', 'NETWORK_ERROR']) {
      expect(mapSubmitError(new ApiError(0, code, 'x'))).toEqual({
        kind: 'connection',
        message: CONNECTION_MESSAGE,
      });
    }
  });

  it('uses the shared copy for the rest, including rate limits', () => {
    expect(mapSubmitError(new ApiError(429, 'RATE_LIMITED', 'x'))).toEqual({
      kind: 'other',
      message: 'Too many tries. Please wait a few seconds and try again.',
    });
  });

  it("puts nginx's 413 (an HTML body, so no error code) on both tiles", async () => {
    const error = await parseErrorResponse(
      new Response('<html><body>413 Request Entity Too Large</body></html>', {
        status: 413,
        headers: { 'Content-Type': 'text/html' },
      }),
    );
    expect(mapSubmitError(error)).toEqual({
      kind: 'photos',
      sides: ['front', 'back'],
      message: TOO_BIG_MESSAGE,
    });
  });

  it("finds the side in the API's own messages", () => {
    const sidesOf = (message: string) => {
      const failure = mapSubmitError(new ApiError(400, 'INVALID_ID_CARD_FILE', message));
      return failure.kind === 'photos' ? failure.sides : failure.kind;
    };
    expect(sidesOf('The front photo is too big. Please use a photo under 5 MB.')).toEqual([
      'front',
    ]);
    expect(sidesOf('The back photo could not be read. Please send another photo.')).toEqual([
      'back',
    ]);
    expect(sidesOf('The back photo is missing. Please choose one.')).toEqual(['back']);
    // These name no side: both tiles.
    expect(sidesOf('Please send a JPEG, PNG, WebP or HEIC photo.')).toEqual(['front', 'back']);
    expect(sidesOf('Your photos are too big. Please use photos under 5 MB each.')).toEqual([
      'front',
      'back',
    ]);
  });

  it('uses the generic copy for anything that is not an API error', () => {
    expect(mapSubmitError(new TypeError('boom'))).toEqual({
      kind: 'other',
      message: 'Something went wrong. Please try again.',
    });
    expect(mapSubmitError(undefined)).toMatchObject({ kind: 'other' });
  });

  it("falls back to the code's copy when INVALID_ONBOARDING has no message", () => {
    expect(mapSubmitError(new ApiError(400, 'INVALID_ONBOARDING', ''))).toEqual({
      kind: 'details',
      message: 'Some of your details are missing or not valid.',
    });
  });

  it('keeps a 500 on the page with the shared copy', () => {
    expect(mapSubmitError(new ApiError(500, 'SERVER_ERROR', 'x'))).toEqual({
      kind: 'other',
      message: 'Something went wrong on our side. Please try again.',
    });
  });
});
