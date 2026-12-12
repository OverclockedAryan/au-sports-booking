import { Info, MessageCircle, Send } from 'lucide-react';
import { useRef, useState } from 'react';
import { flushSync } from 'react-dom';
import { Link, Navigate, useNavigate } from 'react-router';
import { useSession } from '@/auth/useSession';
import { Banner, Button, Checkbox, PageHeader } from '@/components/ui';
import { isApiError } from '@/lib/api/client';
import { getErrorMessage } from '@/lib/api/errors';
import type { IdCardSide, Me } from '@/lib/api/types';
import { ActionBar } from './ActionBar';
import {
  clearOnboardingDraft,
  completeDetails,
  loadPhotoDraft,
  revokePreview,
  savePhotoDraft,
  type OnboardingDetails,
  type PhotoSet,
} from './draft';
import { IdPhotoTile } from './IdPhotoTile';
import { PhotoTipsRow } from './PhotoTips';
import { PhotoError, prepareIdPhoto } from './prepareIdPhoto';
import { useSubmitOnboarding } from './queries';

const SIDES: readonly IdCardSide[] = ['front', 'back'];

/** components.md `<ConsentCheckbox>` — exact wording. */
export const CONSENT_TEXT =
  'I agree that AU sports staff can keep these photos to confirm who I am. They are never shown to other students.';

/**
 * Retention in plain words (business-rules.md Rule 5 / ADR-006): photos are kept for staff
 * re-checks until a Super admin deletes them at the student's request — not for a fixed period.
 */
export const RETENTION_TEXT =
  'We keep the photos so staff can re-check your ID, until you ask the sports office to delete them.';

/** S03 — ID card photos (step 2 of 2). Needs step 1 (draft or the details the server has). */
export default function PhotosPage() {
  const { me } = useSession();
  if (!me) return null;
  const details = completeDetails(me);
  if (!details) return <Navigate to="/onboarding/details" replace />;
  return <PhotosForm me={me} details={details} />;
}

type SideFlags = Record<IdCardSide, boolean>;
type SideErrors = Partial<Record<IdCardSide, string>>;

function PhotosForm({ me, details }: { me: Me; details: OnboardingDetails }) {
  const navigate = useNavigate();
  const submit = useSubmitOnboarding();
  const [photos, setPhotos] = useState<PhotoSet>(() => loadPhotoDraft(me.id));
  const [processing, setProcessing] = useState<SideFlags>({ front: false, back: false });
  const [photoErrors, setPhotoErrors] = useState<SideErrors>({});
  const [consent, setConsent] = useState(false);
  const [consentError, setConsentError] = useState<string>();
  const tileRefs = {
    front: useRef<HTMLButtonElement>(null),
    back: useRef<HTMLButtonElement>(null),
  };
  const consentRef = useRef<HTMLInputElement>(null);
  const submitErrorRef = useRef<HTMLDivElement>(null);
  /** Latest pick per side, so a slow earlier pick can't overwrite a newer one. */
  const picks = useRef<Record<IdCardSide, number>>({ front: 0, back: 0 });

  async function handleFile(side: IdCardSide, file: File) {
    const pick = ++picks.current[side];
    const isLatest = () => picks.current[side] === pick;
    setProcessing((current) => ({ ...current, [side]: true }));
    setPhotoErrors((current) => ({ ...current, [side]: undefined }));
    try {
      const blob = await prepareIdPhoto(file, side);
      if (!isLatest()) return;
      const previewUrl =
        typeof URL.createObjectURL === 'function' ? URL.createObjectURL(blob) : null;
      // The draft module is always current, so two sides finishing together can't clobber each other.
      const latest = loadPhotoDraft(me.id);
      revokePreview(latest[side]);
      const next: PhotoSet = { ...latest, [side]: { blob, previewUrl } };
      savePhotoDraft(me.id, next);
      setPhotos(next);
    } catch (error) {
      if (!isLatest()) return;
      setPhotoErrors((current) => ({
        ...current,
        [side]:
          error instanceof PhotoError
            ? error.message
            : "We couldn't read this photo. Please take it again.",
      }));
    } finally {
      if (isLatest()) setProcessing((current) => ({ ...current, [side]: false }));
    }
  }

  function handleSubmit() {
    const missing: SideErrors = {};
    for (const side of SIDES) {
      if (photos[side]) continue;
      missing[side] = processing[side]
        ? 'This photo is still getting ready. Wait a moment, then try again.'
        : `Add a photo of the ${side} of your ID card.`;
    }
    const needsConsent = !consent;
    if (missing.front || missing.back || needsConsent) {
      flushSync(() => {
        setPhotoErrors((current) => ({ ...current, ...missing }));
        setConsentError(
          needsConsent ? 'Tick the box to agree before you send your photos.' : undefined,
        );
      });
      if (missing.front) tileRefs.front.current?.focus();
      else if (missing.back) tileRefs.back.current?.focus();
      else consentRef.current?.focus();
      return;
    }

    submit.mutate(
      {
        program_id: details.program_id,
        admission_year: details.admission_year,
        consent: true,
        front_image: photos.front!.blob,
        back_image: photos.back!.blob,
      },
      {
        onSuccess: () => {
          clearOnboardingDraft();
          void navigate('/pending', { replace: true });
        },
        onError: () => {
          requestAnimationFrame(() => submitErrorRef.current?.focus());
        },
      },
    );
  }

  const rejectionReason =
    me.verification_status === 'REVOKED' && me.rejection?.message.trim()
      ? me.rejection.message
      : null;

  return (
    <div>
      <PageHeader title="Photograph your AU ID card" />

      {rejectionReason && (
        <div className="mb-4 flex gap-3 rounded-xl border border-amber-line bg-amber-tint p-4 text-ink">
          <MessageCircle
            aria-hidden="true"
            size={22}
            strokeWidth={2}
            className="mt-0.5 shrink-0 text-amber"
          />
          <p className="text-[0.9375rem]">
            <span className="font-semibold text-amber">Sports office said: </span>
            &ldquo;{rejectionReason}&rdquo;
          </p>
        </div>
      )}

      <PhotoTipsRow />

      <div className="mt-5 flex flex-col gap-5">
        {SIDES.map((side) => (
          <IdPhotoTile
            key={side}
            side={side}
            photo={photos[side]}
            processing={processing[side]}
            error={photoErrors[side]}
            buttonRef={tileRefs[side]}
            onSelectFile={(file) => void handleFile(side, file)}
          />
        ))}
      </div>

      <Checkbox
        ref={consentRef}
        className="mt-5"
        label={CONSENT_TEXT}
        aria-describedby="consent-retention"
        checked={consent}
        error={consentError}
        onChange={(event) => {
          setConsent(event.target.checked);
          if (event.target.checked) setConsentError(undefined);
        }}
      />
      <p id="consent-retention" className="pl-8 text-[0.9375rem] text-slate">
        {RETENTION_TEXT}
      </p>

      {submit.isError && (
        <div ref={submitErrorRef} tabIndex={-1} className="mt-5 rounded-xl">
          <Banner
            tone="danger"
            title="Your photos weren't sent"
            text={getErrorMessage(submit.error)}
            action={
              isApiError(submit.error, 'INVALID_ONBOARDING') && (
                <Link
                  to="/onboarding/details"
                  className="inline-flex min-h-11 items-center font-semibold text-au-red underline underline-offset-2"
                >
                  Check your details
                </Link>
              )
            }
          />
        </div>
      )}

      <ActionBar
        note={
          <>
            <Info aria-hidden="true" size={18} strokeWidth={2} className="shrink-0" />
            Usually approved within 1 working day
          </>
        }
      >
        <Button fullWidth leadingIcon={Send} loading={submit.isPending} onClick={handleSubmit}>
          Send for approval
        </Button>
      </ActionBar>
    </div>
  );
}
