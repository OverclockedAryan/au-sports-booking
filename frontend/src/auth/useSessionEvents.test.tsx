import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { act, render, screen, waitFor } from '@testing-library/react';
import { createMemoryRouter, RouterProvider, useLocation } from 'react-router';
import { beforeEach, describe, expect, it, vi } from 'vitest';
import { ToastProvider } from '@/components/ui';
import { ACCESS_DENIED_EVENT, ApiError, SESSION_EXPIRED_EVENT } from '@/lib/api/client';
import { queryKeys } from '@/lib/api/queryKeys';
import { makeMe } from '@/test/utils';
import { useSessionEvents } from './useSessionEvents';

const getMe = vi.fn();
/** GET /me fails (kept off the spy: vitest reports a reset spy's rejected result as an error). */
let meFails = false;
vi.mock('@/lib/api/endpoints', () => ({
  getMe: () => {
    if (!meFails) return getMe() as unknown;
    getMe();
    return Promise.reject(new ApiError(0, 'NETWORK_ERROR', 'x'));
  },
}));

function Probe() {
  useSessionEvents();
  const { pathname, search } = useLocation();
  return <p data-testid="where">{pathname + search}</p>;
}

function setup(initial: string, me: ReturnType<typeof makeMe> | null = makeMe()) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  queryClient.setQueryData(queryKeys.me, me);
  queryClient.setQueryData(['slots'], [1]);
  const router = createMemoryRouter([{ path: '*', element: <Probe /> }], {
    initialEntries: [initial],
  });
  render(
    <QueryClientProvider client={queryClient}>
      <ToastProvider>
        <RouterProvider router={router} />
      </ToastProvider>
    </QueryClientProvider>,
  );
  return { queryClient };
}

const fire = (name: string, error: ApiError) =>
  act(() => {
    window.dispatchEvent(new CustomEvent(name, { detail: error }));
  });

describe('useSessionEvents', () => {
  beforeEach(() => {
    getMe.mockReset();
    meFails = false;
  });

  it('many parallel 401s give one toast, one redirect with next preserved, and clear the cache', async () => {
    const { queryClient } = setup('/my-bookings?tab=past');
    const error = new ApiError(401, 'UNAUTHENTICATED', 'x');
    for (let i = 0; i < 10; i++) fire(SESSION_EXPIRED_EVENT, error);
    await waitFor(() =>
      expect(screen.getByTestId('where')).toHaveTextContent(
        '/login?next=%2Fmy-bookings%3Ftab%3Dpast',
      ),
    );
    expect(screen.getAllByText('Your session has ended. Please sign in again.')).toHaveLength(1);
    expect(queryClient.getQueryData(queryKeys.me)).toBeNull();
    expect(queryClient.getQueryData(['slots'])).toBeUndefined();
  });

  it.each([
    [
      'FORBIDDEN_ROLE',
      "You don't have access to this. Ask a Super admin if something needs fixing.",
    ],
    ['FORBIDDEN', "You don't have access to this page."],
  ])('%s refetches /me, toasts and goes home', async (code, sentence) => {
    getMe.mockResolvedValue(makeMe({ role: code === 'FORBIDDEN' ? 'student' : 'reception_admin' }));
    setup('/admin/settings');
    fire(ACCESS_DENIED_EVENT, new ApiError(403, code, 'x'));
    await waitFor(() =>
      expect(screen.getByTestId('where')).toHaveTextContent(
        code === 'FORBIDDEN' ? '/book' : '/admin',
      ),
    );
    expect(getMe).toHaveBeenCalledTimes(1);
    expect(screen.getByText(sentence)).toBeInTheDocument();
  });

  it('ACCOUNT_UNVERIFIED refetches /me and leaves routing to the guards', async () => {
    getMe.mockResolvedValue(makeMe({ verification_status: 'REVOKED' }));
    setup('/book');
    fire(ACCESS_DENIED_EVENT, new ApiError(403, 'ACCOUNT_UNVERIFIED', 'x'));
    await waitFor(() => expect(getMe).toHaveBeenCalledTimes(1));
    expect(screen.getByTestId('where')).toHaveTextContent('/book');
  });

  it('a 401 while already signed out does nothing (no toast, no redirect)', async () => {
    setup('/book', null);
    fire(SESSION_EXPIRED_EVENT, new ApiError(401, 'UNAUTHENTICATED', 'x'));
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.getByTestId('where')).toHaveTextContent('/book');
    expect(screen.queryByText('Your session has ended. Please sign in again.')).toBeNull();
  });

  it('a 401 on /login itself toasts but does not add /login as its own next', async () => {
    setup('/login?next=%2Fbook');
    fire(SESSION_EXPIRED_EVENT, new ApiError(401, 'UNAUTHENTICATED', 'x'));
    await screen.findByText('Your session has ended. Please sign in again.');
    expect(screen.getByTestId('where')).toHaveTextContent('/login?next=%2Fbook');
  });

  it('several FORBIDDEN_ROLE at once: one GET /me, one toast', async () => {
    getMe.mockResolvedValue(makeMe({ role: 'view_only' }));
    setup('/admin/staff');
    for (let i = 0; i < 5; i++) fire(ACCESS_DENIED_EVENT, new ApiError(403, 'FORBIDDEN_ROLE', 'x'));
    await waitFor(() => expect(screen.getByTestId('where')).toHaveTextContent('/admin'));
    expect(getMe).toHaveBeenCalledTimes(1);
    expect(
      screen.getAllByText(
        "You don't have access to this. Ask a Super admin if something needs fixing.",
      ),
    ).toHaveLength(1);
  });

  it('FORBIDDEN_ROLE when GET /me fails: no toast and no navigation', async () => {
    meFails = true;
    setup('/admin/staff');
    fire(ACCESS_DENIED_EVENT, new ApiError(403, 'FORBIDDEN_ROLE', 'x'));
    await waitFor(() => expect(getMe.mock.calls).toHaveLength(1));
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.getByTestId('where')).toHaveTextContent('/admin/staff');
    expect(screen.queryByText(/You don't have access/)).toBeNull();
  });

  it.each([
    ['the session ended meanwhile', null],
    ['the user is now a student', makeMe()],
  ])('FORBIDDEN_ROLE when %s: no toast and no navigation', async (_name, me) => {
    getMe.mockResolvedValue(me);
    setup('/admin/staff');
    fire(ACCESS_DENIED_EVENT, new ApiError(403, 'FORBIDDEN_ROLE', 'x'));
    await waitFor(() => expect(getMe).toHaveBeenCalledTimes(1));
    await new Promise((r) => setTimeout(r, 20));
    expect(screen.getByTestId('where')).toHaveTextContent('/admin/staff');
    expect(screen.queryByText(/You don't have access/)).toBeNull();
  });
});
