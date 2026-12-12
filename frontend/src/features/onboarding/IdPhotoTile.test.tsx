import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { IdPhotoTile } from './IdPhotoTile';

const createObjectURL = vi.fn(() => 'blob:thumb');
const revokeObjectURL = vi.fn();

beforeEach(() => {
  createObjectURL.mockClear();
  revokeObjectURL.mockClear();
  Object.defineProperty(URL, 'createObjectURL', { configurable: true, value: createObjectURL });
  Object.defineProperty(URL, 'revokeObjectURL', { configurable: true, value: revokeObjectURL });
});

const base = { side: 'front' as const, processing: false, onSelectFile: () => {} };

describe('IdPhotoTile', () => {
  it('is empty with a picker that has no capture attribute', () => {
    render(<IdPhotoTile {...base} photo={undefined} />);
    expect(screen.getByRole('button', { name: /Take a photo of the front/ })).toBeInTheDocument();
    const input = screen.getByLabelText('Front photo of your ID card');
    expect(input).toHaveAttribute('accept', 'image/*,.heic,.heif');
    expect(input).not.toHaveAttribute('capture');
  });

  it('hands the picked file over', async () => {
    const onSelectFile = vi.fn();
    render(<IdPhotoTile {...base} photo={undefined} onSelectFile={onSelectFile} />);
    const picked = new File([new Uint8Array(4)], 'a.jpg', { type: 'image/jpeg' });
    await userEvent.upload(screen.getByLabelText('Front photo of your ID card'), picked);
    expect(onSelectFile).toHaveBeenCalledWith(picked);
  });

  it('shows the processing state', () => {
    render(<IdPhotoTile {...base} photo={undefined} processing />);
    expect(screen.getByRole('status')).toHaveTextContent('Getting your photo ready…');
  });

  it('shows a thumbnail with Retake, and revokes it when replaced or unmounted', () => {
    const first = new Blob(['a'], { type: 'image/jpeg' });
    const { rerender, unmount } = render(<IdPhotoTile {...base} photo={first} />);
    expect(screen.getByText('Front added')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Retake/ })).toBeInTheDocument();
    expect(screen.getByRole('img')).toHaveAttribute('src', 'blob:thumb');

    rerender(<IdPhotoTile {...base} photo={new Blob(['b'], { type: 'image/jpeg' })} />);
    expect(revokeObjectURL).toHaveBeenCalledTimes(1);
    unmount();
    expect(revokeObjectURL).toHaveBeenCalledTimes(2);
  });

  it('shows the error line', () => {
    render(
      <IdPhotoTile
        {...base}
        photo={undefined}
        error="This photo couldn't be read. Take it again, or choose a JPEG or PNG."
      />,
    );
    expect(screen.getByText(/couldn't be read/)).toBeInTheDocument();
  });
});
