/**
 * Every route of the app. Pages are lazy-loaded from src/features/<feature>/<Name>Page.tsx and
 * must `export default` their component. Route `handle` = { title, screens, step, ... }
 * (see layouts/routeHandle.ts). Guards: RequireStudent (by student stage), RequireStaff
 * (optionally by permission), RedirectIfSignedIn (login).
 */
import { type ComponentType } from 'react';
import { createBrowserRouter, Navigate, type RouteObject } from 'react-router';
import { RedirectIfSignedIn, RequireStaff, RequireStudent, RootRedirect } from '@/auth/guards';
import type { Permission } from '@/auth/permissions';
import { FullPageSpinner } from '@/components/ui';
import NotFoundPage from '@/features/errors/NotFoundPage';
import { RouteErrorBoundary } from '@/features/errors/RouteErrorBoundary';
import { OnboardingLayout } from '@/layouts/OnboardingLayout';
import { RootLayout } from '@/layouts/RootLayout';
import type { RouteHandle } from '@/layouts/routeHandle';
import { StaffLayout } from '@/layouts/StaffLayout';
import { StudentLayout } from '@/layouts/StudentLayout';

type PageModule = { default: ComponentType };

/** `lazy` for a page module with a default export. */
const page = (load: () => Promise<PageModule>) => async () => ({
  Component: (await load()).default,
});

/** A staff page that also needs a permission (others see "You don't have access to this page"). */
function staffPage(
  path: string,
  permission: Permission | null,
  load: () => Promise<PageModule>,
  handle: RouteHandle,
): RouteObject {
  const leaf: RouteObject = { index: true, lazy: page(load), handle };
  return permission
    ? { path, element: <RequireStaff permission={permission} />, children: [leaf] }
    : { path, children: [leaf] };
}

export const routes: RouteObject[] = [
  {
    id: 'root',
    element: <RootLayout />,
    errorElement: <RouteErrorBoundary />,
    hydrateFallbackElement: <FullPageSpinner />,
    children: [
      { index: true, element: <RootRedirect /> },

      /* ── Sign in ─────────────────────────────────────────────────────────── */
      {
        element: <RedirectIfSignedIn />,
        children: [
          {
            path: 'login',
            lazy: page(() => import('@/features/auth/LoginPage')),
            handle: { title: 'Sign in', screens: ['S01'] } satisfies RouteHandle,
          },
        ],
      },

      /* ── Student onboarding & status pages ───────────────────────────────── */
      {
        // 'pending' too: S04 "Change my details or photos" re-opens the steps (the API only
        // refuses APPROVED students). TODO(contract): pages.md doesn't list pending students here.
        element: <RequireStudent allow={['needs_onboarding', 'rejected', 'expired', 'pending']} />,
        children: [
          {
            element: <OnboardingLayout />,
            children: [
              {
                path: 'onboarding',
                children: [
                  { index: true, element: <Navigate to="/onboarding/details" replace /> },
                  {
                    path: 'details',
                    lazy: page(() => import('@/features/onboarding/DetailsPage')),
                    handle: {
                      title: 'Your details',
                      appBarTitle: 'Set up your account',
                      screens: ['S02'],
                      step: 1,
                      totalSteps: 2,
                    } satisfies RouteHandle,
                  },
                  {
                    path: 'photos',
                    lazy: page(() => import('@/features/onboarding/PhotosPage')),
                    handle: {
                      title: 'ID card photos',
                      appBarTitle: 'Set up your account',
                      screens: ['S03'],
                      step: 2,
                      totalSteps: 2,
                      backTo: '/onboarding/details',
                    } satisfies RouteHandle,
                  },
                ],
              },
            ],
          },
        ],
      },
      {
        element: <RequireStudent allow={['pending']} />,
        children: [
          {
            element: <OnboardingLayout />,
            children: [
              {
                path: 'pending',
                lazy: page(() => import('@/features/onboarding/PendingPage')),
                handle: { title: 'Waiting for approval', screens: ['S04'] } satisfies RouteHandle,
              },
            ],
          },
        ],
      },
      {
        element: <RequireStudent allow={['rejected']} />,
        children: [
          {
            element: <OnboardingLayout />,
            children: [
              {
                path: 'rejected',
                lazy: page(() => import('@/features/onboarding/RejectedPage')),
                handle: { title: 'Photos not accepted', screens: ['S11'] } satisfies RouteHandle,
              },
            ],
          },
        ],
      },
      {
        element: <RequireStudent allow={['expired']} />,
        children: [
          {
            element: <OnboardingLayout />,
            children: [
              {
                path: 'reverify',
                lazy: page(() => import('@/features/onboarding/ReverifyPage')),
                handle: { title: 'Access ended', screens: ['S13'] } satisfies RouteHandle,
              },
            ],
          },
        ],
      },

      /* ── Approved students ────────────────────────────────────────────────── */
      {
        // Students who aren't approved yet can look at the times (read-only, with a banner back to
        // their status page — pages.md); booking itself is refused by the server.
        element: <RequireStudent allow={['pending', 'rejected', 'expired', 'approved']} />,
        children: [
          {
            element: <StudentLayout />,
            children: [
              {
                // Deep link for "Invite friends": /book?sport=<id>&venue=<id>&start=<iso>
                path: 'book',
                lazy: page(() => import('@/features/booking/BookPage')),
                handle: {
                  title: 'Book a court',
                  screens: ['S05', 'S06', 'S07', 'S08', 'SD01', 'SD02'],
                } satisfies RouteHandle,
              },
            ],
          },
        ],
      },
      {
        element: <RequireStudent />,
        children: [
          {
            element: <StudentLayout />,
            children: [
              {
                path: 'my-bookings',
                lazy: page(() => import('@/features/my-bookings/MyBookingsPage')),
                handle: { title: 'My bookings', screens: ['S09', 'S10'] } satisfies RouteHandle,
              },
              {
                path: 'profile',
                lazy: page(() => import('@/features/profile/ProfilePage')),
                handle: { title: 'Profile & rules', screens: ['S12'] } satisfies RouteHandle,
              },
            ],
          },
        ],
      },

      /* ── Staff (/admin/*) ─────────────────────────────────────────────────── */
      {
        path: 'admin',
        element: <RequireStaff />,
        children: [
          {
            element: <StaffLayout />,
            children: [
              {
                index: true,
                lazy: page(() => import('@/features/staff-home/StaffHomePage')),
                handle: { title: 'Home', screens: ['AD01', 'AD10', 'AM01'] } satisfies RouteHandle,
              },
              staffPage('today', 'view_bookings', () => import('@/features/today/TodayPage'), {
                title: 'Today',
                screens: ['AD02', 'AD11', 'AM02', 'AM03', 'AM12'],
              }),
              staffPage(
                'verifications',
                'review_ids',
                () => import('@/features/verifications/VerificationsPage'),
                {
                  title: 'ID checks',
                  screens: ['AD03', 'AM04', 'AM05', 'AM06'],
                },
              ),
              staffPage('blocks', 'block_courts', () => import('@/features/blocks/BlocksPage'), {
                title: 'Block courts',
                screens: ['AD04', 'AM07', 'AM08', 'AM09'],
              }),
              staffPage('venues', 'manage_setup', () => import('@/features/venues/VenuesPage'), {
                title: 'Courts & spots',
                screens: ['AD07', 'AM11'],
              }),
              staffPage(
                'programs',
                'manage_setup',
                () => import('@/features/programs/ProgramsPage'),
                {
                  title: 'Programmes',
                  screens: [],
                },
              ),
              staffPage('staff', 'manage_staff', () => import('@/features/staff/StaffPage'), {
                title: 'Staff & roles',
                screens: ['AD05', 'AD06'],
              }),
              staffPage(
                'settings',
                'manage_setup',
                () => import('@/features/settings/SettingsPage'),
                {
                  title: 'Booking rules',
                  screens: ['AD08'],
                },
              ),
              staffPage('history', 'view_history', () => import('@/features/history/HistoryPage'), {
                title: 'History & export',
                screens: ['AD09'],
              }),
              staffPage('audit', 'view_audit_log', () => import('@/features/audit/AuditPage'), {
                title: 'Activity log',
                screens: [],
              }),
              staffPage('more', null, () => import('@/features/more/MorePage'), {
                title: 'More',
                screens: ['AM10'],
              }),
              staffPage('help', null, () => import('@/features/help/HelpPage'), {
                title: 'Help & how-to',
                screens: [],
              }),
            ],
          },
        ],
      },

      { path: '*', element: <NotFoundPage /> },
    ],
  },
];

export function createAppRouter() {
  return createBrowserRouter(routes);
}
