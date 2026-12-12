import { QueryClientProvider } from '@tanstack/react-query';
import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createMemoryRouter, Outlet, RouterProvider } from 'react-router';
import { afterAll, afterEach, beforeAll, beforeEach, describe, expect, it } from 'vitest';
import { ToastProvider } from '@/components/ui/toast/ToastProvider';
import { loadPhotoDraft, saveDetailsDraft, savePhotoDraft } from '@/features/onboarding/draft';
import { SESSION_EXPIRED_EVENT } from '@/lib/api/client';
import { resetDb } from '@/mocks/db';
import { server } from '@/mocks/node';
import { setPersonaId } from '@/mocks/personas';
import { ensureMockCsrfCookie } from '@/mocks/utils';
import { createTestQueryClient } from '@/test/utils';
import { SessionProvider } from './SessionProvider';
import { useSession } from './useSession';

beforeAll(() => server.listen({ onUnhandledRequest: 'error' }));
afterEach(() => server.resetHandlers());
afterAll(() => server.close());
beforeEach(() => {
  resetDb();
  ensureMockCsrfCookie();
  sessionStorage.clear();
  setPersonaId('student_new');
});

function Home() {
  const { me, signOut } = useSession();
  if (!me) return <p>Loading</p>;
  return (
    <button type="button" onClick={() => void signOut()}>
      Sign out {me.full_name}
    </button>
  );
}

function renderSession() {
  const router = createMemoryRouter(
    [
      {
        element: (
          <SessionProvider>
            <Outlet />
          </SessionProvider>
        ),
        children: [
          { path: '/', element: <Home /> },
          { path: '/login', element: <p>Sign-in page</p> },
        ],
      },
    ],
    { initialEntries: ['/'] },
  );
  render(
    <QueryClientProvider client={createTestQueryClient()}>
      <ToastProvider>
        <RouterProvider router={router} />
      </ToastProvider>
    </QueryClientProvider>,
  );
}

/** A half-finished onboarding: step 1 in sessionStorage, an ID photo in memory. */
function startOnboarding(userId: string) {
  saveDetailsDraft({ program_id: 1, admission_year: 2025 });
  const front = new File([new Uint8Array(8)], 'front.jpg', { type: 'image/jpeg' });
  savePhotoDraft(userId, { front });
}

describe('SessionProvider: a shared device never hands one student’s onboarding to the next', () => {
  it('forgets the onboarding draft on sign-out', async () => {
    const user = userEvent.setup();
    renderSession();
    const signOut = await screen.findByRole('button', { name: /Sign out/ });
    startOnboarding('u-student-new');

    await user.click(signOut);

    expect(await screen.findByText('Sign-in page')).toBeInTheDocument();
    expect(sessionStorage.getItem('onboarding-draft')).toBeNull();
    expect(loadPhotoDraft('u-student-new')).toEqual({});
  });

  it('forgets the onboarding draft when the session ends', async () => {
    renderSession();
    await screen.findByRole('button', { name: /Sign out/ });
    startOnboarding('u-student-new');

    window.dispatchEvent(new CustomEvent(SESSION_EXPIRED_EVENT));

    expect(await screen.findByText('Your session has ended. Please sign in again.')).toBeVisible();
    expect(sessionStorage.getItem('onboarding-draft')).toBeNull();
    expect(loadPhotoDraft('u-student-new')).toEqual({});
  });
});
