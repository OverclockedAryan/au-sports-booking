# AU Sports Booking — frontend

React 19 + TypeScript (strict) + Vite + Tailwind CSS v4 + React Router v7 + TanStack Query v5.
The backend contract is `docs/03-architecture/api-design.md` (FastAPI under `/api/v1`); in
development the app runs against an in-browser mock backend (MSW) so every screen works without
the API.

## Run it

```bash
pnpm install
pnpm dev          # http://localhost:5173 with the mock backend (VITE_USE_MOCKS=true in .env.development)
```

| Script                         | What it does                                                             |
| ------------------------------ | ------------------------------------------------------------------------ |
| `pnpm dev`                     | Vite dev server (mock areas from `.env.development`, all by default)     |
| `pnpm dev:mocks`               | Dev server with every area mocked (demos, design reviews, personas)      |
| `pnpm dev:api`                 | Dev server with no mocks: everything goes to the real API                |
| `pnpm check:dist`              | After `pnpm build`: fails if `dist/` has MSW code or the mock worker     |
| `pnpm build`                   | Type-check + production build into `dist/` (mock code is not included)   |
| `pnpm preview`                 | Serve `dist/`                                                            |
| `pnpm typecheck`               | `tsc -b`                                                                 |
| `pnpm lint`                    | ESLint (typescript-eslint, react-hooks, jsx-a11y), zero warnings allowed |
| `pnpm test`                    | Vitest + Testing Library (jsdom)                                         |
| `pnpm format` / `format:check` | Prettier                                                                 |

Environment (see `.env.example`; put overrides in `.env.local` / `.env.development.local`):

| Variable                | Default       | Meaning                                                                                                                                                                             |
| ----------------------- | ------------- | ----------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| `VITE_API_BASE_URL`     | `/api/v1`     | Base of the versioned API. The client calls `${VITE_API_BASE_URL}/me` etc.                                                                                                          |
| `VITE_USE_MOCKS`        | `true` in dev | `'true'` starts MSW. Anything else uses the real API (`/api` is proxied to `API_PROXY_TARGET`, default `http://localhost:8000`).                                                    |
| `VITE_GOOGLE_CLIENT_ID` | (empty)       | Google OAuth client ID for /login (same value as the backend's `GOOGLE_CLIENT_ID`). Unset = /login says sign-in isn't set up. Not needed while `auth` is mocked (`pnpm dev:mocks`). |
| `VITE_MOCK_AREAS`       | see below     | Comma-separated areas MSW serves when `VITE_USE_MOCKS=true` (table below). Empty = MSW does not start.                                                                              |

### Per-area mocks and the real API

With `VITE_USE_MOCKS=true` the mock worker registers only the handlers whose path belongs to a
listed area and bypasses everything else, so the other `/api/v1/*` requests go through Vite's
proxy to the real backend (`API_PROXY_TARGET`, default `http://localhost:8000`; the compose
nginx is `http://localhost:8080`). Example, student pages real and Block courts mocked:
`VITE_MOCK_AREAS=staffSetup pnpm dev` (put it in `.env.development.local`).

| Area           | Endpoints                                                                                                                             | Switched off by |
| -------------- | ------------------------------------------------------------------------------------------------------------------------------------- | --------------- |
| `auth`         | `/auth/*`, `GET /me`                                                                                                                  | #83             |
| `onboarding`   | `/programs`, `/me/onboarding`                                                                                                         | #85 (done)      |
| `booking`      | `/sports`, `/slots`, `POST /bookings`                                                                                                 | #86 (done)      |
| `myBookings`   | `POST /bookings/{id}/cancel`, `/me/bookings`, `/me/quota/*`                                                                           | #52, #53        |
| `staffToday`   | `/admin/home`, `/admin/bookings/today`, `/admin/bookings/roster`, `/admin/bookings/*/override`                                        | #87             |
| `idChecks`     | `/admin/users`, `/admin/users/{id}`, `/admin/users/{id}/status`, `/admin/users/{id}/id-card/{side}`, `POST /admin/users/bulk-approve` | #88, #41 (done) |
| `idCheckTools` | `PATCH /admin/users/{id}/verification`, `DELETE /admin/users/{id}/id-card`                                                            | #42, #44        |
| `staffSetup`   | `/admin/blocks*`, `/admin/sports*`, `/admin/venues*`, `/admin/programs*`, `/admin/staff*`, `/admin/settings`                          | #89             |
| `staffReports` | `/admin/bookings/history`, `/admin/analytics`, `/admin/audit-logs`, `/admin/email-outbox*`                                            | #90             |

"Stop access" for an approved student (#42) uses the built `PATCH /admin/users/{id}/status`, so with
`idChecks` on the real API it gets the API's `409 INVALID_STATUS_TRANSITION` until #42 lands; use
`pnpm dev:mocks` to demo it.

Area names are case-sensitive and unknown names are ignored, so a typo can leave an area (or, if
nothing valid is left, MSW itself) off. When a feature moves to the real API, remove its area from `VITE_MOCK_AREAS` in `.env.development`
and `.env.mocks`. The Mock persona button only shows while `auth` is mocked.

**Running against the Docker stack:** `docker compose up`, then
`API_PROXY_TARGET=http://localhost:8080 pnpm dev:api`. The API checks `Origin` on every mutation
(POST/PATCH/DELETE), so `CORS_ORIGINS` must include `http://localhost:5173` (Vite) and
`http://localhost:8080` (compose nginx) in development, or mutations fail with `CSRF_FAILED`.

Production builds never start MSW (dev-only dynamic `import()`), and the build removes
`public/mockServiceWorker.js` from `dist/`; CI runs `pnpm check:dist` to verify both. A
`VITE_USE_MOCKS=true` left in `.env` or `.env.local` (which `vite build` also reads) is ignored
outside the dev server, so a production build always talks to the real API.

### API client behaviour

`apiFetch` copies the `csrf_token` cookie into `X-CSRF-Token` on mutations (a value that can't be a
header is left out); on `403 CSRF_FAILED` it refetches `GET /me` and retries once. No other failure is
retried, so a mutation the server may already have applied is never sent twice. A 401 clears the cache and goes to `/login?next=<path>` with
one toast; 403 `FORBIDDEN` / `FORBIDDEN_ROLE` / `ACCOUNT_UNVERIFIED` refetch `/me` and send the user
home (guards handle unverified students). 429 errors carry `retryAfterSeconds` (see
`useRetryAfter`); requests time out after 20 s (60 s uploads) as `TIMEOUT`; `ApiError.requestId`
comes from `X-Request-ID`. Error copy is `messageForCode` / `getErrorMessage` (error-handling.md).

CI: `.github/workflows/frontend.yml` runs lint, typecheck, test and build on every PR touching
`frontend/**` (pnpm + Node 24, `pnpm install --frozen-lockfile`).

## Mock backend and personas

- `src/mocks/db.ts` seeds **today** (IST) with sample courts, not AU's (real courts are whole
  courts a Super admin adds, #61; production starts with none, #152): Badminton Courts 1–4 (4 spots
  each, Court 5 closed) and Table tennis Tables 1–2 (2 spots) keep the shared-spots screens covered
  until #153, Tennis Court 1 is a whole court; 8 AM–8 PM, 60-min slots;
  a recurring "Practice" block 6–7 PM on Badminton Courts 1–2; a tennis tournament block tomorrow;
  7 students waiting for an ID check; staff Sonia Mehta (Super admin), Ravi Kumar and Pooja Desai
  (Reception admins), Amit Trivedi (View only) and kunal.shah@ (View only, not signed in yet);
  programmes BTech/BSc/BA/BBA/BCom/IMBA/IMBTech/Life Sciences (names only); approved access lasts
  6 months (`verification_validity_months`, ADR-012); activity-log and 7 days of history rows.
- The seed is rebuilt on every page load. Requests take ~300 ms (0 in tests).
- **Mock persona** button (bottom right, dev only): New student (not onboarded) · Student – waiting ·
  Student – photos rejected · Student – approved · Student – access expired · Super admin ·
  Reception admin · View only · Signed out. `GET /me` returns the chosen persona; switching
  navigates to that persona's home. Stored in `localStorage` (`au-mock-persona`).
  Mock "Sign in with Google" signs back in as the last persona used.
- **Mock clock**: the server's "now" starts at 2:20 PM IST on page load (so the grid shows a mix of
  past / open / last spot / full / closed). Change it in the persona menu (9:10 AM, 6:40 PM, real time).
- **Race toggle**: "Next last-spot booking fails with SLOT_FULL" lets you test screen S08.
- If the browser can't register a Service Worker (plain-http LAN address on a phone, embedded
  browsers), the mocks fall back to patching `window.fetch` (ID-card `<img>`s won't load then).
- Unwritten endpoints answer `501 NOT_IMPLEMENTED` with the method and path, so gaps are obvious.

## Folder structure

```
src/
  main.tsx, App.tsx        entry: fonts, CSS, MSW (dev), QueryClient, toasts, router
  router.tsx               every route (lazy pages), guards and route `handle` metadata
  styles/index.css         Tailwind v4 `@theme` brand tokens (default palette switched off)
  assets/brand/            official AU logo SVGs (colour / white; horizontal, vertical, mark)
  auth/                    SessionProvider, useSession/useCan, permissions, guards, student stages, role labels
  components/ui/           the UI kit (import from '@/components/ui')
  components/              Logo, RoleTag, PagePlaceholder, NoAccess, FullPageError
  layouts/                 RootLayout, StudentLayout, OnboardingLayout, StaffLayout, nav config
  lib/api/                 client (apiFetch), types (DTOs), endpoints, queryKeys, core queries, error copy
  lib/                     env, time (IST helpers), constants, cn, initials, queryClient
  features/<feature>/      one folder per page (see table below)
  mocks/                   MSW: db seed, rules, personas, clock, handlers/<area>.ts, browser/node setup
  dev/                     PersonaSwitcher (dev only)
  test/                    Vitest setup + render helpers (makeMe, makeSession, renderRoutes)
```

## Conventions for page work

- **Your page** is `src/features/<feature>/<Name>Page.tsx` with a default export (already wired in
  `router.tsx`; replace the `PagePlaceholder`). Put feature components next to it
  (`features/today/RosterPanel.tsx`) and feature hooks in `features/<feature>/queries.ts`.
- **Data**: always TanStack Query — no `useEffect` fetching. Call the typed functions in
  `lib/api/endpoints.ts`; build keys from `queryKeys` (nest new keys under the existing roots, e.g.
  `queryKeys.admin.today(...)`); poll live views with `refetchInterval` (`POLL_STAFF_LIVE_MS`,
  `POLL_SLOTS_MS`). Core hooks: `useMe`, `useSports`, `useVenues`, `useSlots`, `useQuota`,
  `useMyBookings`, `useCreateBooking`, `useCancelBooking`, `useSettings`, `usePrograms`,
  `useStaffHomeSummary`.
- **Errors**: `apiFetch` throws `ApiError { status, code, message, details }`. Use
  `isApiError(e, 'SLOT_FULL')` to branch and `getErrorMessage(e)` for the plain-English copy from
  `docs/04-engineering/error-handling.md`. A 401 anywhere signs the user out automatically.
- **Permissions**: `useCan(Permission.MANAGE_BOOKINGS)` (or `can(me, …)`). Values are the
  lowercase strings `GET /me` sends in `permissions` (`'manage_bookings'`); the role table is the
  fallback. **Hide, don't disable** what a role can't use. View only copy lives in `auth/roles.ts`.
- **Time**: use `server_time` from responses and the helpers in `lib/time.ts` (`formatTime`,
  `formatTimeRange`, `formatDate`, `istDateTime`), never the device clock, for slot logic.
- **UI**: build from `@/components/ui`; Playfair (`font-display`) only for page titles and
  greetings (`PageHeader`); every icon-only button needs a label; tap targets ≥ 44 px; colour is
  never the only cue (slot words come from `slotStatus()`).
- **Mocks**: add handlers to your area file and stay inside your marked section to avoid merge
  conflicts. Guard with `requireStaff(Permission.X)` / `requireStudent()`, call
  `checkCsrf(request)` on mutations and `logAudit({...})` after staff mutations; use
  `mockNow()` / `mockToday()`; reuse `rules.ts` (`slotWindows`, `confirmedInSlot`, `blockFor`,
  `nextSpotNo`, `toBooking`, `toQueueItem`, …). Write a test with `src/mocks/node.ts` if useful.

| Mock handler file        | Owns                                                                                                                                  |
| ------------------------ | ------------------------------------------------------------------------------------------------------------------------------------- |
| `handlers/auth.ts`       | `/health`, `/auth/google`, `/auth/logout`, `/me` (done)                                                                               |
| `handlers/student.ts`    | `/programs` (done); TODO `POST /me/onboarding` (onboarding pages)                                                                     |
| `handlers/booking.ts`    | `/sports`, `/slots`, `/me/quota/today`, `/bookings`, `/me/bookings`, `/bookings/{id}/cancel` (done)                                   |
| `handlers/staffOps.ts`   | `/admin/home` (done); TODO Today/roster/override (today page), `/admin/users*` (verifications page), history/analytics (history page) |
| `handlers/staffAdmin.ts` | `GET/PATCH /admin/settings` (done); TODO sports/venues (venues page), programmes, blocks, staff, audit-logs                           |

## Routes and wireframes

| Route                             | Page file                                      | Guard                                       | Wireframes                     |
| --------------------------------- | ---------------------------------------------- | ------------------------------------------- | ------------------------------ |
| `/login`                          | `features/auth/LoginPage.tsx`                  | signed-out only                             | S01                            |
| `/onboarding/details`             | `features/onboarding/DetailsPage.tsx`          | student: not onboarded / rejected / expired | S02                            |
| `/onboarding/photos`              | `features/onboarding/PhotosPage.tsx`           | same                                        | S03                            |
| `/pending`                        | `features/onboarding/PendingPage.tsx`          | student: waiting                            | S04                            |
| `/rejected`                       | `features/onboarding/RejectedPage.tsx`         | student: rejected                           | S11                            |
| `/reverify`                       | `features/onboarding/ReverifyPage.tsx`         | student: expired                            | S13                            |
| `/book` (`?sport=&venue=&start=`) | `features/booking/BookPage.tsx`                | approved student                            | S05, S06, S07, S08, SD01, SD02 |
| `/my-bookings`                    | `features/my-bookings/MyBookingsPage.tsx`      | approved student                            | S09, S10                       |
| `/profile`                        | `features/profile/ProfilePage.tsx`             | approved student                            | S12                            |
| `/admin`                          | `features/staff-home/StaffHomePage.tsx`        | staff                                       | AD01, AD10, AM01               |
| `/admin/today`                    | `features/today/TodayPage.tsx`                 | `view_bookings`                             | AD02, AD11, AM02, AM03, AM12   |
| `/admin/verifications`            | `features/verifications/VerificationsPage.tsx` | `review_ids`                                | AD03, AM04, AM05, AM06         |
| `/admin/blocks`                   | `features/blocks/BlocksPage.tsx`               | `block_courts`                              | AD04, AM07, AM08, AM09         |
| `/admin/venues`                   | `features/venues/VenuesPage.tsx`               | `manage_setup`                              | AD07, AM11                     |
| `/admin/programs`                 | `features/programs/ProgramsPage.tsx`           | `manage_setup`                              | —                              |
| `/admin/staff`                    | `features/staff/StaffPage.tsx`                 | `manage_staff`                              | AD05, AD06                     |
| `/admin/settings`                 | `features/settings/SettingsPage.tsx`           | `manage_setup`                              | AD08                           |
| `/admin/history`                  | `features/history/HistoryPage.tsx`             | `view_history`                              | AD09                           |
| `/admin/audit`                    | `features/audit/AuditPage.tsx`                 | `view_audit_log`                            | —                              |
| `/admin/more`                     | `features/more/MorePage.tsx`                   | staff                                       | AM10                           |
| `/admin/help`                     | `features/help/HelpPage.tsx`                   | staff                                       | —                              |
| `/`                               | redirect to the user's home                    |                                             |                                |
| `*`                               | `features/errors/NotFoundPage.tsx`             |                                             |                                |

Student stages: not onboarded → `/onboarding/details`, waiting → `/pending`, rejected → `/rejected`,
expired → `/reverify`, approved → `/book`; staff → `/admin`; signed out → `/login`. A staff member
opening a page their role can't use sees "You don't have access to this page"; students opening
`/admin/*` go to their own home. Wireframe PNGs use the same IDs (`S05-book-a-court.png`, …).

## Contract notes

`lib/api/types.ts` mirrors api-design.md field-for-field. Anything the docs don't define is marked
`// TODO(contract): not in api-design.md` — search for it before relying on such a field.
