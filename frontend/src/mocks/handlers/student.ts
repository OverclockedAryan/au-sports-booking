/**
 * Student account endpoints: programmes + onboarding.
 * Owners: onboarding pages (S02–S04, S11, S13) and profile (S12).
 */
import { http, HttpResponse } from 'msw';
import type { IdCardSide } from '@/lib/api/types';
import { mockNow, mockToday } from '../clock';
import { db } from '../db';
import { effectiveStatus, toMe } from '../rules';
import { api, apiError, checkCsrf, requireStudent } from '../utils';

/** api-design.md: JPEG / PNG / WebP, plus HEIC / HEIF as a server-side fallback; max 5 MB each. */
const ID_CARD_TYPES = ['image/jpeg', 'image/png', 'image/webp', 'image/heic', 'image/heif'];
const ID_CARD_MAX_BYTES = 5 * 1024 * 1024;

/** Same as the API (`admission_year_range()`): the current IST year or up to 10 years before it. */
const ADMISSION_YEAR_LOOKBACK = 10;

/* The API's messages (backend/app/api/v1/me.py, app/services/onboarding.py, id_card_images.py):
 * the pages show them and pick the tile from "front"/"back" in them. */
const UNREADABLE_FORM_MESSAGE = "We couldn't read that form. Please try again.";
const ALREADY_APPROVED_MESSAGE = 'Your ID is already approved.';
const INVALID_PROGRAM_MESSAGE = 'Choose your programme from the list.';
const INVALID_ADMISSION_YEAR_MESSAGE = 'Choose the year you joined AU.';
const CONSENT_REQUIRED_MESSAGE = 'Please tick the box to agree to us keeping your photos.';
/** Names no side: the server finds the type from the bytes, before it knows anything else. */
const INVALID_TYPE_MESSAGE = 'Please send a JPEG, PNG, WebP or HEIC photo.';

/** Blob check that works across realms (browser File, undici File in Node tests). */
function isBlobLike(value: unknown): value is Blob {
  return (
    typeof value === 'object' &&
    value !== null &&
    typeof (value as Blob).size === 'number' &&
    typeof (value as Blob).type === 'string' &&
    typeof (value as Blob).arrayBuffer === 'function'
  );
}

/** `_read_photo` in me.py: the part must be a file. */
function checkIdCardPresent(value: FormDataEntryValue | null, side: IdCardSide): Blob | Response {
  if (!isBlobLike(value)) {
    return apiError(
      400,
      'INVALID_ID_CARD_FILE',
      `The ${side} photo is missing. Please choose one.`,
    );
  }
  return value;
}

/** `process_id_card`: empty, over 5 MB, then the type (the mock trusts the declared type). */
function checkIdCardFile(value: Blob, side: IdCardSide): Response | null {
  if (value.size === 0) {
    return apiError(
      400,
      'INVALID_ID_CARD_FILE',
      `The ${side} photo is empty. Please choose a photo.`,
    );
  }
  if (value.size > ID_CARD_MAX_BYTES) {
    return apiError(
      400,
      'INVALID_ID_CARD_FILE',
      `The ${side} photo is too big. Please use a photo under 5 MB.`,
    );
  }
  if (!ID_CARD_TYPES.includes(value.type.toLowerCase())) {
    return apiError(400, 'INVALID_ID_CARD_FILE', INVALID_TYPE_MESSAGE);
  }
  return null;
}

export const studentHandlers = [
  /** Active programmes for the onboarding dropdown. */
  http.get(api('/programs'), () => HttpResponse.json(db.programs.filter((p) => p.is_active))),

  /**
   * [Students only] `POST /me/onboarding` — multipart: program_id, admission_year, consent=true,
   * front_image, back_image. Staff get 403 FORBIDDEN_ROLE; APPROVED students 400
   * INVALID_ONBOARDING. On success the student is PENDING (again), the new photos replace any old
   * ones and the updated `Me` is returned.
   */
  http.post(api('/me/onboarding'), async ({ request }) => {
    const user = requireStudent();
    if (user instanceof Response) return user;
    const csrf = checkCsrf(request);
    if (csrf) return csrf;

    // Same order as the API: form, both parts present, caller's status, details, then the files.
    let form: FormData;
    try {
      form = await request.formData();
    } catch {
      return apiError(400, 'INVALID_ONBOARDING', UNREADABLE_FORM_MESSAGE);
    }

    const front = checkIdCardPresent(form.get('front_image'), 'front');
    if (front instanceof Response) return front;
    const back = checkIdCardPresent(form.get('back_image'), 'back');
    if (back instanceof Response) return back;

    // Like `_assert_can_upload`: an approval past verified_until already reads EXPIRED.
    if (effectiveStatus(user) === 'APPROVED') {
      return apiError(400, 'INVALID_ONBOARDING', ALREADY_APPROVED_MESSAGE);
    }

    const programId = Number(form.get('program_id'));
    const program = db.programs.find((p) => p.id === programId && p.is_active);
    if (!program) return apiError(400, 'INVALID_ONBOARDING', INVALID_PROGRAM_MESSAGE);

    const year = Number(form.get('admission_year'));
    const thisYear = Number(mockToday().slice(0, 4));
    if (!Number.isInteger(year) || year > thisYear || year < thisYear - ADMISSION_YEAR_LOOKBACK) {
      return apiError(400, 'INVALID_ONBOARDING', INVALID_ADMISSION_YEAR_MESSAGE);
    }

    if (form.get('consent') !== 'true') {
      return apiError(400, 'INVALID_ONBOARDING', CONSENT_REQUIRED_MESSAGE);
    }

    const fileError = checkIdCardFile(front, 'front') ?? checkIdCardFile(back, 'back');
    if (fileError) return fileError;

    const now = mockNow().toISOString();
    // A re-upload after a rejection or expiry (or while still waiting) is a resubmission.
    user.is_resubmission = user.onboarding_complete;
    user.program_id = program.id;
    user.admission_year = year;
    user.onboarding_complete = true;
    user.verification_status = 'PENDING';
    user.id_card_uploaded_at = now;
    user.id_card_consent_at = now;
    user.id_card_photos = { front, back };
    user.rejection_reason = null;
    user.rejected_at = null;
    user.rejected_by_name = null;

    return HttpResponse.json(toMe(user));
  }),
];
