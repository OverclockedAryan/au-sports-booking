import { QueryClientProvider, type QueryClient } from '@tanstack/react-query';
import { render } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { createMemoryRouter, RouterProvider, type InitialEntry } from 'react-router';
import { ToastProvider } from '@/components/ui';
import { setPersonaId, type PersonaId } from '@/mocks/personas';
import { ensureMockCsrfCookie } from '@/mocks/utils';
import { routes } from '@/router';
import { createTestQueryClient } from './utils';

/**
 * Render the whole app (real routes, guards, layouts, lazy pages and SessionProvider) against the
 * MSW mock backend, signed in as a mock persona. `GET /me` really runs, so session handling,
 * redirects and permissions are exercised end to end.
 */
export function renderApp(
  path: InitialEntry = '/',
  {
    persona = 'student_approved',
    queryClient = createTestQueryClient(),
    csrfCookie = true,
  }: { persona?: PersonaId; queryClient?: QueryClient; csrfCookie?: boolean } = {},
) {
  setPersonaId(persona);
  if (csrfCookie) ensureMockCsrfCookie();
  const router = createMemoryRouter(routes, { initialEntries: [path] });
  const user = userEvent.setup();
  const view = render(
    <QueryClientProvider client={queryClient}>
      <ToastProvider>
        <RouterProvider router={router} />
      </ToastProvider>
    </QueryClientProvider>,
  );
  return { ...view, user, router, queryClient };
}

/** Remove the CSRF cookie (as after it expired or was never set). */
export function clearCsrfCookie(): void {
  document.cookie = 'csrf_token=; expires=Thu, 01 Jan 1970 00:00:00 GMT; path=/';
}
