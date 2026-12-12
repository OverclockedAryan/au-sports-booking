import { Camera, CircleAlert, CircleCheck, IdCard, RotateCw } from 'lucide-react';
import { useEffect, useId, useRef, useState, type Ref } from 'react';
import { Spinner } from '@/components/ui';
import type { IdCardSide } from '@/lib/api/types';
import { cn } from '@/lib/cn';

/** What the file picker offers. No `capture`, so phones offer the camera and the gallery. */
export const PHOTO_ACCEPT = 'image/*,.heic,.heif';

export interface IdPhotoTileProps {
  side: IdCardSide;
  /** The prepared file; the tile makes (and revokes) its own thumbnail URL. */
  photo: Blob | undefined;
  /** The picked file is being converted/compressed. */
  processing: boolean;
  /** Plain-English problem with this side (missing on submit, unreadable file, …). */
  error?: string;
  onSelectFile: (file: File) => void;
  /** The tile's main button (focused when this side has a problem). */
  buttonRef?: Ref<HTMLButtonElement>;
}

/**
 * Front / back ID photo tile (components.md `<IdPhotoTile>`): empty → processing → done, with an
 * error state. No `capture` attribute, so phones offer both the camera and the gallery.
 */
export function IdPhotoTile({
  side,
  photo,
  processing,
  error,
  onSelectFile,
  buttonRef,
}: IdPhotoTileProps) {
  const inputRef = useRef<HTMLInputElement>(null);
  const errorId = useId();
  const sideWord = side === 'front' ? 'front' : 'back';
  const SideWord = side === 'front' ? 'Front' : 'Back';
  const openPicker = () => inputRef.current?.click();
  const [preview, setPreview] = useState<{ blob: Blob; url: string } | null>(null);
  const [brokenUrl, setBrokenUrl] = useState<string | null>(null);

  useEffect(() => {
    if (!photo || typeof URL.createObjectURL !== 'function') return;
    const url = URL.createObjectURL(photo);
    // Syncs React with an external resource (a blob URL) that must be revoked on cleanup.
    // eslint-disable-next-line react-hooks/set-state-in-effect
    setPreview({ blob: photo, url });
    return () => {
      URL.revokeObjectURL(url); // replaced or unmounted
    };
  }, [photo]);
  const previewUrl = preview && preview.blob === photo ? preview.url : null;

  const input = (
    <input
      ref={inputRef}
      type="file"
      accept={PHOTO_ACCEPT}
      tabIndex={-1}
      aria-label={`${SideWord} photo of your ID card`}
      className="hidden"
      onChange={(event) => {
        const file = event.target.files?.[0];
        event.target.value = ''; // picking the same file again still fires onChange
        if (file) onSelectFile(file);
      }}
    />
  );

  const errorLine = error && (
    <p
      id={errorId}
      className="mt-2 flex items-start justify-center gap-1.5 text-[0.9375rem] font-semibold text-danger"
    >
      <CircleAlert aria-hidden="true" size={18} strokeWidth={2} className="mt-0.5 shrink-0" />
      {error}
    </p>
  );

  if (processing) {
    return (
      <div className="flex min-h-36 flex-col items-center justify-center rounded-xl border-2 border-line bg-white p-5 text-charcoal">
        {input}
        <div className="flex items-center gap-3">
          <Spinner size={24} label={null} className="text-au-red" />
          <p role="status" className="font-semibold">
            Getting your photo ready…
          </p>
        </div>
        {errorLine}
      </div>
    );
  }

  if (photo) {
    return (
      <div
        className={cn('rounded-xl border-2 bg-white p-3', error ? 'border-danger' : 'border-green')}
      >
        {input}
        <div className="flex items-center gap-4">
          <div className="flex h-28 w-36 shrink-0 items-center justify-center overflow-hidden rounded-lg bg-booked text-slate sm:w-44">
            {previewUrl && brokenUrl !== previewUrl ? (
              <img
                onError={() => setBrokenUrl(previewUrl)}
                src={previewUrl}
                alt={`${SideWord} of your ID card, as you took it`}
                className="size-full object-cover"
              />
            ) : (
              <IdCard aria-hidden="true" size={36} strokeWidth={2} />
            )}
          </div>
          <div className="flex min-w-0 flex-col gap-0.5">
            <p className="flex items-center gap-1.5 text-lg font-bold text-green">
              <CircleCheck aria-hidden="true" size={22} strokeWidth={2} className="shrink-0" />
              {SideWord} added
            </p>
            <p className="text-[0.9375rem] text-slate">Check that the text is easy to read.</p>
            <button
              ref={buttonRef}
              type="button"
              onClick={openPicker}
              aria-describedby={error ? errorId : undefined}
              className="-ml-2 inline-flex min-h-11 w-fit items-center gap-1.5 rounded-lg px-2 text-lg font-bold text-au-red hover:bg-au-red-tint"
            >
              <RotateCw aria-hidden="true" size={20} strokeWidth={2} />
              Retake<span className="sr-only"> the {sideWord} photo</span>
            </button>
          </div>
        </div>
        {errorLine}
      </div>
    );
  }

  return (
    <div
      className={cn(
        'rounded-xl border-2 border-dashed p-3',
        error ? 'border-danger bg-danger-tint' : 'border-au-red/70 bg-au-red-tint',
      )}
    >
      {input}
      <button
        ref={buttonRef}
        type="button"
        onClick={openPicker}
        aria-describedby={error ? errorId : undefined}
        className="flex w-full flex-col items-center gap-1 rounded-lg px-2 py-3 text-center"
      >
        <span className="mb-2 flex size-14 items-center justify-center rounded-full bg-white text-au-red">
          <Camera aria-hidden="true" size={28} strokeWidth={2} />
        </span>
        <span className="text-lg font-bold text-au-red">Take a photo of the {sideWord}</span>
        <span className="text-[0.9375rem] text-slate">or choose from your gallery</span>
      </button>
      {errorLine}
    </div>
  );
}
