import { Info, MessageCircle, Send } from 'lucide-react';
import { useRef, useState } from 'react';
import { flushSync } from 'react-dom';
import { Navigate, useNavigate } from 'react-router';
import { useSession } from '@/auth/useSession';
import { Banner, Button, Checkbox, PageHeader } from '@/components/ui';
import type { IdCardSide, Me } from '@/lib/api/types';
import { ActionBar } from './ActionBar';
import {
  clearOnboardingDraft,
  completeDetails,
  loadPhotoDraft,
  savePhotoDraft,
  type OnboardingDetails,
  type PhotoSet,
} from './draft';
import { IdPhotoTile } from './IdPhotoTile';
import { PhotoTipsRow } from './PhotoTips';
import { PhotoError, prepareIdPhoto, UNREADABLE_MESSAGE } from './imagePipeline';
import { useSubmitOnboarding } from './queries';
import { mapSubmitError } from './submitErrors';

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
  /** One photo at a time (memory on low-end phones): picks wait for the one before. */
  const queue = useRef<Promise<void>>(Promise.resolve());
  /**
   * Set from the first tap until the request settles: `submit.isPending` (and the disabled
   * button) only arrive with the next render, too late for a quick second tap.
   */
  const sending = useRef(false);

  function handleFile(side: IdCardSide, file: File) {
    const pick = ++picks.current[side];
    const isLatest = () => picks.current[side] === pick;
    setProcessing((current) => ({ ...current, [side]: true }));
    setPhotoErrors((current) => ({ ...current, [side]: undefined }));
    queue.current = queue.current.then(async () => {
      try {
        if (!isLatest()) return;
        const prepared = await prepareIdPhoto(file);
        if (!isLatest()) return;
        const next: PhotoSet = { ...loadPhotoDraft(me.id), [side]: prepared };
        savePhotoDraft(me.id, next);
        setPhotos(next);
        // Drops a "still getting ready" message from a Send tapped meanwhile.
        setPhotoErrors((current) => ({ ...current, [side]: undefined }));
      } catch (error) {
        if (!isLatest()) return;
        setPhotoErrors((current) => ({
          ...current,
          [side]: error instanceof PhotoError ? error.message : UNREADABLE_MESSAGE,
        }));
      } finally {
        if (isLatest()) setProcessing((current) => ({ ...current, [side]: false }));
      }
    });
  }

  function handleSubmit() {
    if (sending.current) return;
    const missing: SideErrors = {};
    for (const side of SIDES) {
      // A retake still getting ready must not send the photo it replaces.
      if (photos[side] && !processing[side]) continue;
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

    sending.current = true;
    submit.mutate(
      {
        program_id: details.program_id,
        admission_year: details.admission_year,
        consent: true,
        front_image: photos.front!,
        back_image: photos.back!,
      },
      {
        onSuccess: () => {
          clearOnboardingDraft();
          void navigate('/pending', { replace: true });
        },
        onError: (error) => {
          const failure = mapSubmitError(error);
          if (failure.kind === 'details') {
            void navigate('/onboarding/details', { state: { notice: failure.message } });
          } else if (failure.kind === 'photos') {
            setPhotoErrors((current) => ({
              ...current,
              ...Object.fromEntries(failure.sides.map((side) => [side, failure.message])),
            }));
            requestAnimationFrame(() => tileRefs[failure.sides[0]].current?.focus());
          } else {
            requestAnimationFrame(() => submitErrorRef.current?.focus());
          }
        },
        onSettled: () => {
          sending.current = false;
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
            onSelectFile={(file) => handleFile(side, file)}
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

      {submit.isError && mapSubmitError(submit.error).kind !== 'photos' && (
        <div ref={submitErrorRef} tabIndex={-1} className="mt-5 rounded-xl">
          <Banner
            tone="danger"
            title="Your photos weren't sent"
            text={mapSubmitError(submit.error).message}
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
          {submit.isPending ? 'Sending…' : 'Send for approval'}
        </Button>
      </ActionBar>
    </div>
  );
}
