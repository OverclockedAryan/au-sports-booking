import { act, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createMemoryRouter, RouterProvider } from 'react-router';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { RedirectIfSignedIn } from '@/auth/guards';
import { ApiError } from '@/lib/api/client';
import { signInWithGoogle } from '@/lib/api/endpoints';
import type * as Endpoints from '@/lib/api/endpoints';
import { queryKeys } from '@/lib/api/queryKeys';
import {
  createTestQueryClient,
  makeMe,
  makeSession,
  renderRoutes,
  renderWithProviders,
} from '@/test/utils';
import LoginPage from './LoginPage';

const envMock = vi.hoisted(() => ({
  apiBaseUrl: '/api/v1',
  useMocks: false,
  authMocked: false,
  googleClientId: 'test-client-id.apps.googleusercontent.com',
  isDev: true,
}));
vi.mock('@/lib/env', () => ({ env: envMock }));

vi.mock('@/lib/api/endpoints', async (importOriginal) => ({
  ...(await importOriginal<typeof Endpoints>()),
  signInWithGoogle: vi.fn(),
}));

// Stand-in for Google's button: "Google OK" gives a credential, "Google fails" calls onError.
// With `renderNothing` it draws nothing, like a blocked script.
const google = vi.hoisted(() => ({ renderNothing: false }));
vi.mock('@react-oauth/google', () => ({
  GoogleOAuthProvider: ({ children }: { children: React.ReactNode }) => <>{children}</>,
  GoogleLogin: ({
    onSuccess,
    onError,
  }: {
    onSuccess: (r: { credential?: string }) => void;
    onError: () => void;
  }) =>
    google.renderNothing ? null : (
      <div>
        <button onClick={() => onSuccess({ credential: 'google-id-token' })}>Google OK</button>
        <button onClick={() => onSuccess({})}>Google no credential</button>
        <button onClick={onError}>Google fails</button>
      </div>
    ),
}));

const loginRoute = [{ path: '/login', element: <LoginPage /> }];

beforeEach(() => {
  envMock.authMocked = false;
  envMock.googleClientId = 'test-client-id.apps.googleusercontent.com';
  google.renderNothing = false;
  vi.mocked(signInWithGoogle).mockReset();
});

describe('LoginPage (S01)', () => {
  it('explains how the app works and keeps the AU-only line', async () => {
    renderRoutes(loginRoute, { initialPath: '/login' });
    expect(
      screen.getByRole('heading', { level: 1, name: 'Book a sports court in under a minute' }),
    ).toBeInTheDocument();
    expect(await screen.findByRole('button', { name: 'Google OK' })).toBeInTheDocument();
    expect(screen.getByText('Only @ahduni.edu.in accounts can sign in')).toBeInTheDocument();
    expect(screen.getAllByRole('listitem').map((li) => li.textContent)).toEqual([
      'Sign in with your AU Google account',
      'Upload your ID card once — staff approve it',
      'Pick a court and time, tap Book',
    ]);
  });

  it('sends the Google credential as the id token and caches the returned Me', async () => {
    const user = userEvent.setup();
    const me = makeMe();
    vi.mocked(signInWithGoogle).mockResolvedValue(me);
    const queryClient = createTestQueryClient();
    renderRoutes(loginRoute, { initialPath: '/login', queryClient });

    await user.click(await screen.findByRole('button', { name: 'Google OK' }));

    expect(signInWithGoogle).toHaveBeenCalledWith('google-id-token');
    expect(await screen.findByRole('status')).toBeInTheDocument();
    expect(queryClient.getQueryData(queryKeys.me)).toEqual(me);
  });

  it('says to use an AU account on 403 DOMAIN_RESTRICTED', async () => {
    const user = userEvent.setup();
    vi.mocked(signInWithGoogle).mockRejectedValue(
      new ApiError(403, 'DOMAIN_RESTRICTED', 'server words'),
    );
    renderRoutes(loginRoute, { initialPath: '/login' });
    await user.click(await screen.findByRole('button', { name: 'Google OK' }));
    expect(
      await screen.findByText('Please sign in with your @ahduni.edu.in Google account.'),
    ).toBeInTheDocument();
  });

  it('a 401 from POST /auth/google says the Google sign-in failed, not that a session ended', async () => {
    const user = userEvent.setup();
    vi.mocked(signInWithGoogle).mockRejectedValue(
      new ApiError(401, 'UNAUTHENTICATED', 'server words'),
    );
    renderRoutes(loginRoute, { initialPath: '/login' });
    await user.click(await screen.findByRole('button', { name: 'Google OK' }));
    expect(
      await screen.findByText("Your Google sign-in didn't work. Please try again."),
    ).toBeInTheDocument();
    expect(screen.queryByText(/Your session has ended/)).not.toBeInTheDocument();
  });

  it('a 503 (Google certificates unreachable) ends with the request reference', async () => {
    const user = userEvent.setup();
    vi.mocked(signInWithGoogle).mockRejectedValue(
      new ApiError(503, 'SERVICE_UNAVAILABLE', 'x', undefined, { requestId: 'abcdef0123' }),
    );
    renderRoutes(loginRoute, { initialPath: '/login' });
    await user.click(await screen.findByRole('button', { name: 'Google OK' }));
    expect(await screen.findByText(/Reference: abcdef01/)).toBeInTheDocument();
  });

  it('uses the shared copy for rate limits and network errors', async () => {
    const user = userEvent.setup();
    vi.mocked(signInWithGoogle)
      .mockRejectedValueOnce(new ApiError(429, 'RATE_LIMITED', 'x'))
      .mockRejectedValueOnce(new ApiError(0, 'NETWORK_ERROR', 'x'));
    renderRoutes(loginRoute, { initialPath: '/login' });
    await user.click(await screen.findByRole('button', { name: 'Google OK' }));
    expect(await screen.findByText(/Too many tries/)).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Google OK' }));
    expect(await screen.findByText(/couldn't reach the server/)).toBeInTheDocument();
  });

  it("shows Google's own error and a missing credential as a retryable message", async () => {
    const user = userEvent.setup();
    renderRoutes(loginRoute, { initialPath: '/login' });
    await user.click(await screen.findByRole('button', { name: 'Google fails' }));
    expect(screen.getByText("Google sign-in didn't work. Please try again.")).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: 'Google no credential' }));
    expect(screen.getByText("Google sign-in didn't work. Please try again.")).toBeInTheDocument();
    expect(signInWithGoogle).not.toHaveBeenCalled();
  });

  it('puts messages in a polite live region', async () => {
    renderRoutes(loginRoute, { initialPath: '/login' });
    expect(await screen.findByRole('status')).toHaveAttribute('aria-live', 'polite');
  });

  it("says Google couldn't load when the button is missing after 8 seconds", async () => {
    google.renderNothing = true;
    vi.useFakeTimers({ shouldAdvanceTime: true });
    try {
      renderRoutes(loginRoute, { initialPath: '/login' });
      await screen.findByRole('status');
      await act(async () => {
        await vi.advanceTimersByTimeAsync(8100);
      });
      expect(screen.getByText(/Google sign-in couldn't load/)).toBeInTheDocument();
    } finally {
      vi.useRealTimers();
    }
  });

  it('fails gracefully with a clear message when VITE_GOOGLE_CLIENT_ID is unset', () => {
    envMock.googleClientId = '';
    renderRoutes(loginRoute, { initialPath: '/login' });
    expect(screen.getByText(/VITE_GOOGLE_CLIENT_ID is missing/)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: 'Google OK' })).not.toBeInTheDocument();
  });

  it('offers the mock sign-in while the auth area is mocked', async () => {
    const user = userEvent.setup();
    envMock.authMocked = true;
    vi.mocked(signInWithGoogle).mockResolvedValue(makeMe());
    renderRoutes(loginRoute, { initialPath: '/login' });
    await user.click(screen.getByRole('button', { name: /Continue with AU Google account/ }));
    expect(signInWithGoogle).toHaveBeenCalledWith('mock-google-id-token');
  });

  it.each([
    ['Google', false, 'Google OK'],
    ['mock', true, /Continue with AU Google account/],
  ])(
    'says "Signing you in…" (a real ellipsis) while the %s sign-in is in flight',
    async (_name, mocked, button) => {
      const user = userEvent.setup();
      envMock.authMocked = mocked;
      vi.mocked(signInWithGoogle).mockReturnValue(new Promise(() => {}));
      renderRoutes(loginRoute, { initialPath: '/login' });
      await user.click(await screen.findByRole('button', { name: button }));
      expect(await screen.findByRole('status')).toHaveTextContent('Signing you in…');
      expect(document.body.textContent).not.toContain('�');
    },
  );
});

describe('RedirectIfSignedIn', () => {
  afterEach(() => vi.restoreAllMocks());

  function renderAt(url: string) {
    const router = createMemoryRouter(
      [
        { element: <RedirectIfSignedIn />, children: [{ path: '/login', element: <p>Login</p> }] },
        { path: '/book', element: <p>Book page</p> },
        { path: '/admin', element: <p>Admin home</p> },
      ],
      { initialEntries: [url] },
    );
    renderWithProviders(<RouterProvider router={router} />, { session: makeSession(makeMe()) });
    return router;
  }

  it('returns a signed-in user to ?next', async () => {
    const router = renderAt('/login?next=' + encodeURIComponent('/book?sport=1&venue=2'));
    expect(await screen.findByText('Book page')).toBeInTheDocument();
    expect(router.state.location.search).toBe('?sport=1&venue=2');
  });

  it.each(['//evil.example', 'https://evil.example'])('ignores next=%s', async (next) => {
    renderAt('/login?next=' + encodeURIComponent(next));
    expect(await screen.findByText('Book page')).toBeInTheDocument();
  });
});
