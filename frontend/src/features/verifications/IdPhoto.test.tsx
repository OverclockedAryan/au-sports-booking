import { fireEvent, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { describe, expect, it } from 'vitest';
import { IdPhoto } from './IdPhoto';
import { PHOTO_ERROR_TEXT } from './photos';

describe('IdPhoto', () => {
  it('shows alt text, then an error with a retry that busts the cache', async () => {
    render(
      <IdPhoto
        userId="u1"
        name="Riya Shah"
        side="front"
        zoomHint="Click to zoom"
        onZoom={() => {}}
      />,
    );
    const image = screen.getByAltText("Front of Riya Shah's ID card");
    expect(image.getAttribute('src')).toMatch(/\/admin\/users\/u1\/id-card\/front$/);

    fireEvent.error(image);
    expect(screen.getByText(PHOTO_ERROR_TEXT)).toBeInTheDocument();
    await userEvent.click(screen.getByRole('button', { name: 'Try again' }));

    const retried = screen.getByAltText("Front of Riya Shah's ID card");
    expect(retried.getAttribute('src')).toMatch(/\/id-card\/front\?retry=1$/);
  });
});
