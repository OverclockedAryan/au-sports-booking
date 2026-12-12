/**
 * What the student has entered so far, kept between the two onboarding routes:
 * - step 1 (programme id + admission year only) in sessionStorage under `onboarding-draft`, so a
 *   reload on step 2 keeps it; cleared after a successful submit;
 * - step 2 photos in memory only (large files; never written to storage), for one user id.
 * Both are cleared after a successful submit, on sign-out and when the session ends.
 */
import type { IdCardSide, Me } from '@/lib/api/types';

export interface OnboardingDetails {
  program_id: number;
  admission_year: number;
}

/** The files that will be uploaded, per side. Thumbnails are made (and revoked) by the tile. */
export type PhotoSet = Partial<Record<IdCardSide, File>>;

const DETAILS_KEY = 'onboarding-draft';

function session(): Storage | null {
  try {
    return typeof sessionStorage === 'undefined' ? null : sessionStorage;
  } catch {
    return null;
  }
}

export function loadDetailsDraft(): OnboardingDetails | null {
  try {
    const raw = session()?.getItem(DETAILS_KEY);
    if (!raw) return null;
    const parsed = JSON.parse(raw) as Partial<OnboardingDetails>;
    if (!Number.isInteger(parsed.program_id) || !Number.isInteger(parsed.admission_year)) {
      return null;
    }
    return { program_id: parsed.program_id!, admission_year: parsed.admission_year! };
  } catch {
    return null;
  }
}

export function saveDetailsDraft(details: OnboardingDetails): void {
  try {
    session()?.setItem(
      DETAILS_KEY,
      JSON.stringify({ program_id: details.program_id, admission_year: details.admission_year }),
    );
  } catch {
    // Private mode / storage full: the photos step falls back to the details in `me`.
  }
}

/**
 * Step-1 values for this student: the draft if there is one, else what the server already knows
 * (rejected, expired or waiting students re-checking their ID), else nothing.
 */
export function currentDetails(me: Me): Partial<OnboardingDetails> {
  const draft = loadDetailsDraft();
  if (draft) return draft;
  return {
    program_id: me.program?.id ?? undefined,
    admission_year: me.admission_year ?? undefined,
  };
}

/** Both step-1 values, or null if step 1 still needs doing. */
export function completeDetails(me: Me): OnboardingDetails | null {
  const { program_id, admission_year } = currentDetails(me);
  return program_id !== undefined && admission_year !== undefined
    ? { program_id, admission_year }
    : null;
}

/** Same as the API: `backend/app/services/onboarding.py` accepts this year minus 10 to this year (IST). */
export const ADMISSION_YEAR_MAX_AGE_YEARS = 10;

/** Admission-year options, newest first: exactly the range `POST /me/onboarding` accepts. */
export function admissionYears(currentYear: number): number[] {
  return Array.from({ length: ADMISSION_YEAR_MAX_AGE_YEARS + 1 }, (_, i) => currentYear - i);
}

/** Kept per user id, so on a shared device one student's ID photos never show for the next. */
let photoDraft: { userId: string; photos: PhotoSet } | null = null;

export function loadPhotoDraft(userId: string): PhotoSet {
  return photoDraft?.userId === userId ? { ...photoDraft.photos } : {};
}

export function savePhotoDraft(userId: string, photos: PhotoSet): void {
  photoDraft = { userId, photos: { ...photos } };
}

/** After a successful submit, a sign-out or the end of the session: forget everything. */
export function clearOnboardingDraft(): void {
  try {
    session()?.removeItem(DETAILS_KEY);
  } catch {
    // Storage unavailable: nothing was saved there either.
  }
  photoDraft = null;
}
