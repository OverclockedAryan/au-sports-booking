import { afterEach, describe, expect, it, vi } from 'vitest';
import { shareOrCopy } from './invite';

const data = {
  title: 'Badminton · Court 2',
  text: 'I booked Badminton · Court 2 for Fri 11 Dec at 5:00 PM.',
  url: 'http://x/book',
};

function setNavigator(share: unknown, writeText: unknown) {
  vi.stubGlobal('navigator', { share, canShare: undefined, clipboard: { writeText } });
}

afterEach(() => vi.unstubAllGlobals());

describe('shareOrCopy (Invite friends)', () => {
  it('uses the share sheet when there is one', async () => {
    const share = vi.fn().mockResolvedValue(undefined);
    const writeText = vi.fn();
    setNavigator(share, writeText);
    await expect(shareOrCopy(data)).resolves.toBe('shared');
    expect(share).toHaveBeenCalledWith(data);
    expect(writeText).not.toHaveBeenCalled();
  });

  it('does nothing more when the student dismisses the share sheet', async () => {
    const share = vi.fn().mockRejectedValue(new DOMException('closed', 'AbortError'));
    const writeText = vi.fn();
    setNavigator(share, writeText);
    await expect(shareOrCopy(data)).resolves.toBe('cancelled');
    expect(writeText).not.toHaveBeenCalled();
  });

  it('copies the link when sharing is unavailable', async () => {
    const writeText = vi.fn().mockResolvedValue(undefined);
    setNavigator(undefined, writeText);
    await expect(shareOrCopy(data)).resolves.toBe('copied');
    expect(writeText).toHaveBeenCalledWith(data.url);
  });

  it('copies the link when sharing fails for another reason', async () => {
    const share = vi.fn().mockRejectedValue(new DOMException('no gesture', 'NotAllowedError'));
    const writeText = vi.fn().mockResolvedValue(undefined);
    setNavigator(share, writeText);
    await expect(shareOrCopy(data)).resolves.toBe('copied');
  });

  it('reports "failed" when the clipboard is unavailable too (plain-HTTP LAN)', async () => {
    vi.stubGlobal('navigator', {});
    await expect(shareOrCopy(data)).resolves.toBe('failed');
  });
});
