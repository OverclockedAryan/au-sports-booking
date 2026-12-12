import { fireEvent, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { submitOnboarding } from '@/lib/api/endpoints';
import type * as Endpoints from '@/lib/api/endpoints';
import { ApiError } from '@/lib/api/client';
import { queryKeys } from '@/lib/api/queryKeys';
import type { Me } from '@/lib/api/types';
import { createTestQueryClient, makeMe, makeSession, renderRoutes } from '@/test/utils';
import { clearOnboardingDraft, saveDetailsDraft } from './draft';
import { prepareIdPhoto } from './imagePipeline';
import type * as ImagePipeline from './imagePipeline';
import PhotosPage, { CONSENT_TEXT, RETENTION_TEXT } from './PhotosPage';

// Canvas/HEIC work can't run in jsdom: hand the picked file straight back.
vi.mock('./imagePipeline', async (importOriginal) => ({
  ...(await importOriginal<typeof ImagePipeline>()),
  prepareIdPhoto: vi.fn((file: File) => Promise.resolve(file)),
}));

vi.mock('@/lib/api/endpoints', async (importOriginal) => ({
  ...(await importOriginal<typeof Endpoints>()),
  submitOnboarding: vi.fn(),
}));

const NEW_STUDENT = makeMe({
  id: 'u-new',
  full_name: 'Tanvi Kapoor',
  verification_status: 'PENDING',
  onboarding_complete: false,
  program: null,
  admission_year: null,
  verified_until: null,
});

const jpeg = (name: string) => new File([new Uint8Array(64)], name, { type: 'image/jpeg' });

function renderPhotos(me: Me = NEW_STUDENT) {
  const queryClient = createTestQueryClient();
  queryClient.setQueryData(queryKeys.me, me);
  const view = renderRoutes(
    [
      { path: '/onboarding/photos', element: <PhotosPage /> },
      { path: '/onboarding/details', element: <p>Details step</p> },
      { path: '/pending', element: <p>Waiting page</p> },
    ],
    { initialPath: '/onboarding/photos', session: makeSession(me), queryClient },
  );
  return { ...view, queryClient };
}

beforeEach(() => {
  sessionStorage.clear();
  clearOnboardingDraft();
  Object.defineProperty(URL, 'createObjectURL', {
    configurable: true,
    value: vi.fn(() => 'blob:preview'),
  });
  Object.defineProperty(URL, 'revokeObjectURL', { configurable: true, value: vi.fn() });
  vi.mocked(submitOnboarding).mockReset();
});

describe('PhotosPage (S03)', () => {
  it('sends students who skipped step 1 back to it', async () => {
    renderPhotos();
    expect(await screen.findByText('Details step')).toBeInTheDocument();
  });

  it('highlights the missing photo instead of disabling the button', async () => {
    const user = userEvent.setup();
    saveDetailsDraft({ program_id: 1, admission_year: 2024 });
    renderPhotos();

    expect(screen.getByText('All 4 corners')).toBeInTheDocument();
    await user.upload(screen.getByLabelText('Front photo of your ID card'), jpeg('front.jpg'));
    expect(await screen.findByText('Front added')).toBeInTheDocument();
    const consent = screen.getByRole('checkbox', { name: CONSENT_TEXT });
    // Retention in plain words: kept until deleted on request (never "permanently").
    expect(consent).toHaveAccessibleDescription(RETENTION_TEXT);
    expect(RETENTION_TEXT).toMatch(/until you ask the sports office to delete them/);
    await user.click(consent);

    const send = screen.getByRole('button', { name: 'Send for approval' });
    expect(send).toBeEnabled();
    await user.click(send);

    expect(screen.getByText('Add a photo of the back of your ID card.')).toBeInTheDocument();
    const backTile = screen.getByRole('button', { name: /Take a photo of the back/ });
    expect(backTile).toHaveFocus();
    expect(backTile).toHaveAccessibleDescription('Add a photo of the back of your ID card.');
    expect(submitOnboarding).not.toHaveBeenCalled();
  });

  it('asks for both photos and the consent tick', async () => {
    const user = userEvent.setup();
    saveDetailsDraft({ program_id: 1, admission_year: 2024 });
    renderPhotos();

    await user.click(screen.getByRole('button', { name: 'Send for approval' }));

    expect(screen.getByText('Add a photo of the front of your ID card.')).toBeInTheDocument();
    expect(screen.getByText('Add a photo of the back of your ID card.')).toBeInTheDocument();
    expect(
      screen.getByText('Tick the box to agree before you send your photos.'),
    ).toBeInTheDocument();
    expect(screen.getByRole('button', { name: /Take a photo of the front/ })).toHaveFocus();
    expect(submitOnboarding).not.toHaveBeenCalled();
  });

  it('sends the details and both photos, then shows the waiting page', async () => {
    const user = userEvent.setup();
    saveDetailsDraft({ program_id: 1, admission_year: 2024 });
    const pending = { ...NEW_STUDENT, onboarding_complete: true, verification_status: 'PENDING' };
    vi.mocked(submitOnboarding).mockResolvedValue(pending as Me);
    const { queryClient } = renderPhotos();

    await user.upload(screen.getByLabelText('Front photo of your ID card'), jpeg('front.jpg'));
    await user.upload(screen.getByLabelText('Back photo of your ID card'), jpeg('back.jpg'));
    await screen.findByText('Back added');
    await user.click(screen.getByRole('checkbox', { name: CONSENT_TEXT }));
    await user.click(screen.getByRole('button', { name: 'Send for approval' }));

    expect(await screen.findByText('Waiting page')).toBeInTheDocument();
    expect(submitOnboarding).toHaveBeenCalledWith(
      expect.objectContaining({ program_id: 1, admission_year: 2024, consent: true }),
    );
    const sent = vi.mocked(submitOnboarding).mock.calls[0][0];
    expect((sent.front_image as File).name).toBe('front.jpg');
    expect((sent.back_image as File).name).toBe('back.jpg');
    expect(queryClient.getQueryData(queryKeys.me)).toEqual(pending);
  });

  it('keeps the student on the page with a plain message when sending fails', async () => {
    const user = userEvent.setup();
    vi.mocked(submitOnboarding).mockRejectedValue(
      new ApiError(400, 'INVALID_ID_CARD_FILE', 'bad file'),
    );
    // A rejected student: details come from the earlier submission, the reason is repeated.
    renderPhotos(
      makeMe({
        id: 'u-rohan',
        verification_status: 'REVOKED',
        rejection: {
          reason_code: 'PHOTO_UNCLEAR',
          message: 'The photo is blurry.',
          rejected_at: '2026-12-10T16:40:00+05:30',
        },
      }),
    );

    expect(screen.getByText(/The photo is blurry\./)).toBeInTheDocument();
    await user.upload(screen.getByLabelText('Front photo of your ID card'), jpeg('front.jpg'));
    await user.upload(screen.getByLabelText('Back photo of your ID card'), jpeg('back.jpg'));
    await screen.findByText('Back added');
    await user.click(screen.getByRole('checkbox', { name: CONSENT_TEXT }));
    await user.click(screen.getByRole('button', { name: 'Send for approval' }));

    // Error on the tiles; both photos are kept for a retake.
    expect(
      await screen.findAllByText('Please upload a JPEG, PNG or WebP photo under 5 MB.'),
    ).toHaveLength(2);
    expect(screen.getByText('Front added')).toBeInTheDocument();
    expect(screen.getByText('Back added')).toBeInTheDocument();
    expect(screen.queryByText('Waiting page')).not.toBeInTheDocument();
  });

  async function fillAndSend(user: ReturnType<typeof userEvent.setup>) {
    await user.upload(screen.getByLabelText('Front photo of your ID card'), jpeg('front.jpg'));
    await user.upload(screen.getByLabelText('Back photo of your ID card'), jpeg('back.jpg'));
    await screen.findByText('Back added');
    await user.click(screen.getByRole('checkbox', { name: CONSENT_TEXT }));
    await user.click(screen.getByRole('button', { name: 'Send for approval' }));
  }

  it('says the photos did not finish sending and keeps them on a timeout', async () => {
    const user = userEvent.setup();
    saveDetailsDraft({ program_id: 1, admission_year: 2024 });
    vi.mocked(submitOnboarding).mockRejectedValue(new ApiError(0, 'TIMEOUT', 'slow'));
    renderPhotos();
    await fillAndSend(user);
    expect(
      await screen.findByText(
        "Your photos didn't finish sending. Check your connection and try again.",
      ),
    ).toBeInTheDocument();
    expect(screen.getByText('Front added')).toBeInTheDocument();
    expect(screen.getByText('Back added')).toBeInTheDocument();
  });

  it('goes back to step 1 with the message on INVALID_ONBOARDING', async () => {
    const user = userEvent.setup();
    saveDetailsDraft({ program_id: 1, admission_year: 2024 });
    vi.mocked(submitOnboarding).mockRejectedValue(
      new ApiError(400, 'INVALID_ONBOARDING', 'Choose the year you joined AU.'),
    );
    renderPhotos();
    await fillAndSend(user);
    expect(await screen.findByText('Details step')).toBeInTheDocument();
  });

  it('does not send the old photo while its retake is still getting ready', async () => {
    const user = userEvent.setup();
    saveDetailsDraft({ program_id: 1, admission_year: 2024 });
    vi.mocked(submitOnboarding).mockResolvedValue({ ...NEW_STUDENT, onboarding_complete: true });
    renderPhotos();
    await user.upload(screen.getByLabelText('Front photo of your ID card'), jpeg('blurry.jpg'));
    await user.upload(screen.getByLabelText('Back photo of your ID card'), jpeg('back.jpg'));
    await screen.findByText('Back added');
    await user.click(screen.getByRole('checkbox', { name: CONSENT_TEXT }));

    // Retake the front; the new photo takes a while to get ready.
    let finish!: (file: File) => void;
    vi.mocked(prepareIdPhoto).mockImplementationOnce(
      () => new Promise<File>((resolve) => (finish = resolve)),
    );
    await user.upload(screen.getByLabelText('Front photo of your ID card'), jpeg('sharp.jpg'));
    expect(await screen.findByText('Getting your photo ready…')).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Send for approval' }));

    expect(submitOnboarding).not.toHaveBeenCalled();
    const wait = 'This photo is still getting ready. Wait a moment, then try again.';
    expect(screen.getByText(wait)).toBeInTheDocument();

    finish(jpeg('sharp.jpg'));
    expect(await screen.findByText('Front added')).toBeInTheDocument();
    expect(screen.queryByText(wait)).not.toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Send for approval' }));
    expect(await screen.findByText('Waiting page')).toBeInTheDocument();
    expect((vi.mocked(submitOnboarding).mock.calls[0][0].front_image as File).name).toBe(
      'sharp.jpg',
    );
  });

  it('sends the photos once when Send is tapped twice before the page updates', async () => {
    const user = userEvent.setup();
    saveDetailsDraft({ program_id: 1, admission_year: 2024 });
    vi.mocked(submitOnboarding).mockReturnValue(new Promise<Me>(() => {}));
    renderPhotos();
    await user.upload(screen.getByLabelText('Front photo of your ID card'), jpeg('front.jpg'));
    await user.upload(screen.getByLabelText('Back photo of your ID card'), jpeg('back.jpg'));
    await screen.findByText('Back added');
    await user.click(screen.getByRole('checkbox', { name: CONSENT_TEXT }));

    const send = screen.getByRole('button', { name: 'Send for approval' });
    fireEvent.click(send);
    fireEvent.click(send);

    await waitFor(() => expect(submitOnboarding).toHaveBeenCalled());
    await new Promise((resolve) => setTimeout(resolve, 20));
    expect(submitOnboarding).toHaveBeenCalledTimes(1);
  });

  it('lets the student send again after a failed attempt', async () => {
    const user = userEvent.setup();
    saveDetailsDraft({ program_id: 1, admission_year: 2024 });
    vi.mocked(submitOnboarding)
      .mockRejectedValueOnce(new ApiError(0, 'NETWORK_ERROR', 'offline'))
      .mockResolvedValueOnce({ ...NEW_STUDENT, onboarding_complete: true });
    renderPhotos();
    await fillAndSend(user);
    expect(await screen.findByText("Your photos weren't sent")).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'Send for approval' }));
    expect(await screen.findByText('Waiting page')).toBeInTheDocument();
    expect(submitOnboarding).toHaveBeenCalledTimes(2);
  });

  it('says "Sending…" on the button while the photos are on their way', async () => {
    const user = userEvent.setup();
    saveDetailsDraft({ program_id: 1, admission_year: 2024 });
    vi.mocked(submitOnboarding).mockReturnValue(new Promise<Me>(() => {}));
    renderPhotos();
    await fillAndSend(user);

    const button = await screen.findByRole('button', { name: 'Sending…' });
    expect(button).toBeDisabled();
    expect(button).toHaveAttribute('aria-busy', 'true');
  });
});
