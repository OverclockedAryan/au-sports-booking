/**
 * Client-side preparation of one ID card photo before upload (ADR-006, components.md
 * `<IdPhotoTile>`). Photos are handled one at a time to save memory on low-end phones.
 *
 * 1. Over 25 MB: refuse.
 * 2. HEIC/HEIF: `heic2any` → JPEG at quality 0.9. If that fails on a file of 5 MB or less, upload
 *    the original (the server converts it with `pillow-heif`) and skip step 3.
 * 3. `browser-image-compression` (max 1 MB, 2000 px, JPEG), skipped for JPEG/WebP that are already
 *    ≤ 1 MB and ≤ 2000 px.
 * 4. Final check: JPEG, PNG, WebP or an unconverted HEIC/HEIF, and ≤ 5 MB (the API limit).
 *
 * Both libraries are loaded with `import()` only when a photo is picked, never in the initial bundle.
 */
import { readImageSize } from './imageSize';

export const MAX_INPUT_BYTES = 25 * 1024 * 1024;
/** api-design.md: max 5 MB per photo. */
export const MAX_UPLOAD_BYTES = 5 * 1024 * 1024;
export const SKIP_COMPRESSION_BYTES = 1024 * 1024;
export const MAX_EDGE_PX = 2000;

export const TOO_BIG_MESSAGE = 'This photo is too big. Take a new photo with your phone camera.';
export const UNREADABLE_MESSAGE =
  "This photo couldn't be read. Take it again, or choose a JPEG or PNG.";

const DIRECT_TYPES = ['image/jpeg', 'image/png', 'image/webp'];
const HEIC_TYPES = ['image/heic', 'image/heif'];

/** A problem the student can fix by choosing or taking another photo; the message is the tile copy. */
export class PhotoError extends Error {
  constructor(message: string) {
    super(message);
    this.name = 'PhotoError';
  }
}

/** HEIC/HEIF by MIME type, or by `.heic` / `.heif` name when the browser gives no type. */
export function isHeic(file: Pick<File, 'type' | 'name'>): boolean {
  const type = file.type.toLowerCase();
  if (HEIC_TYPES.includes(type)) return true;
  return type === '' && /\.(heic|heif)$/i.test(file.name);
}

function heicMimeFor(file: File): string {
  return /\.heif$/i.test(file.name) || file.type.toLowerCase() === 'image/heif'
    ? 'image/heif'
    : 'image/heic';
}

async function heicToJpeg(file: File): Promise<File> {
  const { default: heic2any } = await import('heic2any');
  const result = await heic2any({ blob: file, toType: 'image/jpeg', quality: 0.9 });
  const blob = Array.isArray(result) ? result[0] : result;
  return new File([blob], file.name.replace(/\.(heic|heif)$/i, '') + '.jpg', {
    type: 'image/jpeg',
  });
}

async function compress(file: File): Promise<File> {
  const { default: imageCompression } = await import('browser-image-compression');
  return imageCompression(file, {
    maxSizeMB: 1,
    maxWidthOrHeight: MAX_EDGE_PX,
    useWebWorker: true,
    fileType: 'image/jpeg',
    initialQuality: 0.85,
  });
}

async function canSkipCompression(file: File): Promise<boolean> {
  const type = file.type.toLowerCase();
  if (type !== 'image/jpeg' && type !== 'image/webp') return false;
  if (file.size > SKIP_COMPRESSION_BYTES) return false;
  const size = await readImageSize(file);
  return size !== null && size.width <= MAX_EDGE_PX && size.height <= MAX_EDGE_PX;
}

/**
 * Turn the picked file into the file we upload. Throws `PhotoError` with the tile's plain-English
 * copy; a HEIC that `heic2any` can't convert (and is ≤ 5 MB) is returned unconverted instead.
 */
export async function prepareIdPhoto(file: File): Promise<File> {
  if (file.size > MAX_INPUT_BYTES) throw new PhotoError(TOO_BIG_MESSAGE);

  let current = file;
  if (isHeic(file)) {
    try {
      current = await heicToJpeg(file);
    } catch {
      if (file.size <= MAX_UPLOAD_BYTES) {
        // The server converts it with pillow-heif; make sure it carries a HEIC type.
        return new File([file], file.name, { type: heicMimeFor(file) });
      }
      throw new PhotoError(UNREADABLE_MESSAGE);
    }
  }

  if (!(await canSkipCompression(current))) {
    try {
      current = await compress(current);
    } catch {
      throw new PhotoError(UNREADABLE_MESSAGE);
    }
  }

  if (!DIRECT_TYPES.includes(current.type.toLowerCase()) || current.size > MAX_UPLOAD_BYTES) {
    throw new PhotoError(UNREADABLE_MESSAGE);
  }
  return current;
}
