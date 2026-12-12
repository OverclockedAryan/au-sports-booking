import { act, render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import GoogleSignInButton, { GOOGLE_LOAD_TIMEOUT_MS } from './GoogleSignInButton';

type Draw = 'iframe' | 'button' | 'nothing';
const google = vi.hoisted(() => {
  const state: { draw: Draw; props: Record<string, unknown> } = { draw: 'iframe', props: {} };
  return state;
});
vi.mock('@react-oauth/google', () => ({
  GoogleOAuthProvider: ({
    children,
    clientId,
  }: {
    children: React.ReactNode;
    clientId: string;
  }) => <div data-client-id={clientId}>{children}</div>,
  GoogleLogin: (props: {
    onSuccess: (r: { credential?: string }) => void;
    onError: () => void;
  }) => {
    google.props = props;
    if (google.draw === 'nothing') return null;
    return google.draw === 'iframe' ? (
      <iframe title="Sign in with Google" />
    ) : (
      <div
        role="button"
        tabIndex={0}
        onClick={() => props.onSuccess({ credential: 'tok' })}
        onKeyDown={() => props.onSuccess({ credential: 'tok' })}
      >
        Continue with Google
      </div>
    );
  },
}));

function setup(overrides: Partial<React.ComponentProps<typeof GoogleSignInButton>> = {}) {
  const props = {
    clientId: 'cid.apps.googleusercontent.com',
    onCredential: vi.fn(),
    onError: vi.fn(),
    onLoadTimeout: vi.fn(),
    ...overrides,
  };
  return { props, ...render(<GoogleSignInButton {...props} />) };
}

describe('GoogleSignInButton', () => {
  beforeEach(() => {
    google.draw = 'iframe';
    vi.useFakeTimers({ shouldAdvanceTime: true });
  });
  afterEach(() => vi.useRealTimers());

  it("asks Google for the AU domain, the 'continue with' text and a large rectangular button", () => {
    const { container } = setup();
    expect(container.querySelector('[data-client-id]')).toHaveAttribute(
      'data-client-id',
      'cid.apps.googleusercontent.com',
    );
    expect(google.props).toMatchObject({
      hosted_domain: 'ahduni.edu.in',
      text: 'continue_with',
      size: 'large',
      shape: 'rectangular',
    });
  });

  it('passes the credential on, and a success without one is an error', async () => {
    const user = userEvent.setup({ advanceTimers: vi.advanceTimersByTime.bind(vi) });
    google.draw = 'button';
    const { props } = setup();
    await user.click(screen.getByRole('button', { name: 'Continue with Google' }));
    expect(props.onCredential).toHaveBeenCalledWith('tok');
    act(() => (google.props.onSuccess as (r: object) => void)({}));
    expect(props.onError).toHaveBeenCalledTimes(1);
  });

  it.each(['iframe', 'button'] as const)(
    'does not report a load failure when Google drew its %s in time',
    (draw) => {
      google.draw = draw;
      const { props } = setup();
      act(() => {
        vi.advanceTimersByTime(GOOGLE_LOAD_TIMEOUT_MS + 1000);
      });
      expect(props.onLoadTimeout).not.toHaveBeenCalled();
    },
  );

  it('reports a load failure after 8 s when nothing was drawn, exactly once', () => {
    google.draw = 'nothing';
    const { props } = setup();
    act(() => {
      vi.advanceTimersByTime(GOOGLE_LOAD_TIMEOUT_MS - 1);
    });
    expect(props.onLoadTimeout).not.toHaveBeenCalled();
    act(() => {
      vi.advanceTimersByTime(60_000);
    });
    expect(props.onLoadTimeout).toHaveBeenCalledTimes(1);
  });

  it('leaving /login before 8 s reports nothing', () => {
    google.draw = 'nothing';
    const { props, unmount } = setup();
    unmount();
    act(() => {
      vi.advanceTimersByTime(GOOGLE_LOAD_TIMEOUT_MS * 2);
    });
    expect(props.onLoadTimeout).not.toHaveBeenCalled();
  });

  it('is dimmed and marked busy while a sign-in is in flight', () => {
    const { container } = setup({ disabled: true });
    const box = container.querySelector('[aria-busy="true"]');
    expect(box).toHaveClass('pointer-events-none');
  });
});
