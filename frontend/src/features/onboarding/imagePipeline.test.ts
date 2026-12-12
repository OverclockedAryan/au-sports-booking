import { beforeEach, describe, expect, it, vi } from 'vitest';
import {
  isHeic,
  MAX_INPUT_BYTES,
  MAX_UPLOAD_BYTES,
  PhotoError,
  prepareIdPhoto,
  TOO_BIG_MESSAGE,
  UNREADABLE_MESSAGE,
} from './imagePipeline';

const heic2any = vi.hoisted(() => vi.fn());
const imageCompression = vi.hoisted(() => vi.fn());
const readImageSize = vi.hoisted(() => vi.fn());

vi.mock('heic2any', () => ({ default: heic2any }));
vi.mock('browser-image-compression', () => ({ default: imageCompression }));
vi.mock('./imageSize', () => ({ readImageSize }));

const MB = 1024 * 1024;
const file = (name: string, type: string, bytes = 1000) =>
  new File([new Uint8Array(bytes)], name, { type });

beforeEach(() => {
  heic2any.mockReset();
  imageCompression.mockReset();
  readImageSize.mockReset();
  readImageSize.mockResolvedValue({ width: 1200, height: 800 });
  imageCompression.mockImplementation((f: File) =>
    Promise.resolve(new File([new Uint8Array(500)], f.name, { type: 'image/jpeg' })),
  );
});

describe('isHeic', () => {
  it('detects HEIC and HEIF by MIME type', () => {
    expect(isHeic(file('a.bin', 'image/heic'))).toBe(true);
    expect(isHeic(file('a.bin', 'image/HEIF'))).toBe(true);
    expect(isHeic(file('a.jpg', 'image/jpeg'))).toBe(false);
  });

  it('falls back to the file name when the browser gives no type', () => {
    expect(isHeic(file('IMG_1.HEIC', ''))).toBe(true);
    expect(isHeic(file('IMG_1.heif', ''))).toBe(true);
    expect(isHeic(file('IMG_1.png', ''))).toBe(false);
  });
});

describe('prepareIdPhoto', () => {
  it('refuses inputs over 25 MB without loading anything', async () => {
    const big = file('big.jpg', 'image/jpeg', 10);
    Object.defineProperty(big, 'size', { value: MAX_INPUT_BYTES + 1 });
    await expect(prepareIdPhoto(big)).rejects.toThrow(new PhotoError(TOO_BIG_MESSAGE));
    expect(imageCompression).not.toHaveBeenCalled();
  });

  it('converts HEIC to JPEG at quality 0.9, then compresses', async () => {
    heic2any.mockResolvedValue(new Blob([new Uint8Array(3 * MB)], { type: 'image/jpeg' }));
    const out = await prepareIdPhoto(file('IMG_1.HEIC', '', 4 * MB));
    expect(heic2any).toHaveBeenCalledWith(
      expect.objectContaining({ toType: 'image/jpeg', quality: 0.9 }),
    );
    expect(imageCompression).toHaveBeenCalledWith(expect.objectContaining({ name: 'IMG_1.jpg' }), {
      maxSizeMB: 1,
      maxWidthOrHeight: 2000,
      useWebWorker: true,
      fileType: 'image/jpeg',
      initialQuality: 0.85,
    });
    expect(out.type).toBe('image/jpeg');
  });

  it('uploads the original HEIC when heic2any fails on 5 MB or less', async () => {
    heic2any.mockRejectedValue(new Error('ERR_LIBHEIF'));
    const out = await prepareIdPhoto(file('IMG_2.heic', '', 5 * MB));
    expect(imageCompression).not.toHaveBeenCalled();
    expect(out.name).toBe('IMG_2.heic');
    expect(out.type).toBe('image/heic');
    expect(out.size).toBe(5 * MB);
  });

  it('shows an error when heic2any fails on a HEIC over 5 MB', async () => {
    heic2any.mockRejectedValue(new Error('ERR_LIBHEIF'));
    await expect(prepareIdPhoto(file('IMG_3.heic', 'image/heic', 6 * MB))).rejects.toThrow(
      UNREADABLE_MESSAGE,
    );
  });

  it('skips compression for a small JPEG or WebP within 2000 px', async () => {
    const jpeg = file('a.jpg', 'image/jpeg', MB);
    expect(await prepareIdPhoto(jpeg)).toBe(jpeg);
    const webp = file('a.webp', 'image/webp', 1000);
    expect(await prepareIdPhoto(webp)).toBe(webp);
    expect(imageCompression).not.toHaveBeenCalled();
  });

  it('compresses when the image is over 1 MB, over 2000 px, or a PNG', async () => {
    await prepareIdPhoto(file('a.jpg', 'image/jpeg', MB + 1));
    readImageSize.mockResolvedValue({ width: 4000, height: 3000 });
    await prepareIdPhoto(file('b.jpg', 'image/jpeg', 1000));
    readImageSize.mockResolvedValue({ width: 100, height: 100 });
    await prepareIdPhoto(file('c.png', 'image/png', 1000));
    expect(imageCompression).toHaveBeenCalledTimes(3);
  });

  it('reports an unreadable photo when decoding or compressing fails', async () => {
    imageCompression.mockRejectedValue(new Error('decode'));
    await expect(prepareIdPhoto(file('a.png', 'image/png'))).rejects.toThrow(UNREADABLE_MESSAGE);
    readImageSize.mockResolvedValue(null);
    await expect(prepareIdPhoto(file('a.jpg', 'image/jpeg'))).rejects.toThrow(UNREADABLE_MESSAGE);
  });

  it('rejects a result that is still over 5 MB or not an allowed type', async () => {
    imageCompression.mockResolvedValueOnce(
      new File([new Uint8Array(1)], 'a.jpg', { type: 'image/jpeg' }),
    );
    const huge = file('a.png', 'image/png', 1000);
    const oversized = new File([new Uint8Array(1)], 'x.jpg', { type: 'image/jpeg' });
    Object.defineProperty(oversized, 'size', { value: MAX_UPLOAD_BYTES + 1 });
    imageCompression.mockReset();
    imageCompression.mockResolvedValueOnce(oversized);
    await expect(prepareIdPhoto(huge)).rejects.toThrow(UNREADABLE_MESSAGE);

    imageCompression.mockResolvedValueOnce(
      new File([new Uint8Array(1)], 'a.gif', { type: 'image/gif' }),
    );
    await expect(prepareIdPhoto(file('a.gif', 'image/gif'))).rejects.toThrow(UNREADABLE_MESSAGE);
  });

  it('accepts an input of exactly 25 MB (only bigger is refused)', async () => {
    const edge = file('edge.jpg', 'image/jpeg', 10);
    Object.defineProperty(edge, 'size', { value: MAX_INPUT_BYTES });
    await expect(prepareIdPhoto(edge)).resolves.toMatchObject({ type: 'image/jpeg' });
    expect(imageCompression).toHaveBeenCalledOnce();
  });

  it('never loads heic2any for a JPEG, PNG or WebP', async () => {
    await prepareIdPhoto(file('a.jpg', 'image/jpeg'));
    await prepareIdPhoto(file('a.png', 'image/png'));
    await prepareIdPhoto(file('a.webp', 'image/webp'));
    expect(heic2any).not.toHaveBeenCalled();
  });

  it('keeps a HEIF fallback typed image/heif, by MIME type or by name', async () => {
    heic2any.mockRejectedValue(new Error('ERR_LIBHEIF'));
    await expect(prepareIdPhoto(file('scan.bin', 'image/heif'))).resolves.toMatchObject({
      type: 'image/heif',
    });
    await expect(prepareIdPhoto(file('IMG_4.HEIF', ''))).resolves.toMatchObject({
      type: 'image/heif',
      name: 'IMG_4.HEIF',
    });
    await expect(prepareIdPhoto(file('IMG_5.HEIC', ''))).resolves.toMatchObject({
      type: 'image/heic',
    });
  });

  it('uses the first image when heic2any returns several', async () => {
    const first = new Blob([new Uint8Array(10)], { type: 'image/jpeg' });
    const second = new Blob([new Uint8Array(20)], { type: 'image/jpeg' });
    heic2any.mockResolvedValue([first, second]);
    readImageSize.mockResolvedValue({ width: 800, height: 600 });
    const out = await prepareIdPhoto(file('burst.heic', 'image/heic', 2 * MB));
    expect(out.size).toBe(10);
    expect(out.name).toBe('burst.jpg');
  });

  it('only falls back to the name when the browser gives no type at all', () => {
    expect(isHeic(file('IMG_1.heic', 'application/octet-stream'))).toBe(false);
    expect(isHeic(file('IMG_1.heic.jpg', ''))).toBe(false);
    expect(isHeic(file('heic', ''))).toBe(false);
  });

  it('accepts a final photo of exactly 5 MB', async () => {
    const edge = new File([new Uint8Array(1)], 'x.jpg', { type: 'image/jpeg' });
    Object.defineProperty(edge, 'size', { value: MAX_UPLOAD_BYTES });
    imageCompression.mockResolvedValueOnce(edge);
    await expect(prepareIdPhoto(file('a.png', 'image/png'))).resolves.toBe(edge);
  });

  it('refuses a file that is not an image at all (picker bypassed)', async () => {
    imageCompression.mockRejectedValue(new Error('not an image'));
    readImageSize.mockResolvedValue(null);
    for (const picked of [
      file('id.pdf', 'application/pdf'),
      file('id.svg', 'image/svg+xml'),
      file('empty.jpg', 'image/jpeg', 0),
    ]) {
      await expect(prepareIdPhoto(picked)).rejects.toThrow(new PhotoError(UNREADABLE_MESSAGE));
    }
  });
});
