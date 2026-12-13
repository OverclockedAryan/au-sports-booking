import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { render, type RenderOptions } from '@testing-library/react';
import { type ReactElement, type ReactNode } from 'react';
import { createMemoryRouter, RouterProvider, type RouteObject } from 'react-router';
import { rolePermissions } from '@/auth/permissions';
import { SessionContext, type Session } from '@/auth/sessionContext';
import { ToastProvider } from '@/components/ui';
import type { Me } from '@/lib/api/types';
import { isStaffRole } from '@/lib/api/types';

/**
 * A realistic `Me` for tests; override any field. Like `GET /me`, `permissions` is the server's
 * list for the role (default `id_approver_roles`), and `[]` for students.
 */
export function makeMe(overrides: Partial<Me> = {}): Me {
  const role = overrides.role ?? 'student';
  return {
    permissions: isStaffRole(role) ? [...rolePermissions(role)].sort() : [],
    id: 'u-test',
    email: 'test.user@ahduni.edu.in',
    full_name: 'Test User',
    role: 'student',
    verification_status: 'APPROVED',
    onboarding_complete: true,
    program: { id: 1, name: 'BTech', is_active: true },
    admission_year: 2024,
    verified_until: '2027-05-31',
    id_card_uploaded_at: '2026-08-01T10:00:00+05:30',
    rejection: null,
    settings: {
      opening_time: '08:00',
      closing_time: '20:00',
      slot_duration_mins: 60,
      block_granularity_mins: 15,
      quota_scope: 'per_sport',
      max_courts_per_day: null,
      enable_self_cancellation: true,
      self_cancel_cutoff_mins: 30,
      advance_booking_days: 0,
      no_show_after_mins: 10,
      default_daily_quota: 1,
      walk_in_cutoff_mins: 15,
      verification_validity_months: 6,
    },
    ...overrides,
  };
}

export function makeSession(me: Me | null, overrides: Partial<Session> = {}): Session {
  return {
    status: me ? 'authenticated' : 'unauthenticated',
    me,
    role: me?.role ?? null,
    isStaff: isStaffRole(me?.role),
    error: null,
    signOut: async () => {},
    refresh: async () => {},
    ...overrides,
  };
}

export function createTestQueryClient(): QueryClient {
  return new QueryClient({
    defaultOptions: { queries: { retry: false, staleTime: Infinity }, mutations: { retry: false } },
  });
}

interface ProviderOptions {
  session?: Session;
  queryClient?: QueryClient;
}

function Providers({ children, session, queryClient }: ProviderOptions & { children: ReactNode }) {
  return (
    <QueryClientProvider client={queryClient ?? createTestQueryClient()}>
      <ToastProvider>
        <SessionContext value={session ?? makeSession(null)}>{children}</SessionContext>
      </ToastProvider>
    </QueryClientProvider>
  );
}

/** Render a component with QueryClient, toasts and a stubbed session (no router). */
export function renderWithProviders(
  ui: ReactElement,
  options: ProviderOptions & RenderOptions = {},
) {
  const { session, queryClient, ...renderOptions } = options;
  return render(ui, {
    wrapper: ({ children }) => (
      <Providers session={session} queryClient={queryClient}>
        {children}
      </Providers>
    ),
    ...renderOptions,
  });
}

/** Render routes in a memory router with the same providers. */
export function renderRoutes(
  routes: RouteObject[],
  options: ProviderOptions & { initialPath?: string } = {},
) {
  const router = createMemoryRouter(routes, { initialEntries: [options.initialPath ?? '/'] });
  const result = render(
    <Providers session={options.session} queryClient={options.queryClient}>
      <RouterProvider router={router} />
    </Providers>,
  );
  return { ...result, router };
}
