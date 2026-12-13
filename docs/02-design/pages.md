# Application Pages & Routes (React SPA)

> Routing via **React Router**; data via **TanStack Query**. Live pages poll every 10–15 s (no WebSockets). Page names are the plain-language labels users see. Screen IDs refer to the v2 wireframes ([wireframes.md](./wireframes.md)); components are in [components.md](./components.md).

## 1. Student Pages
| Route | Page name | Who lands here | Screens |
| :--- | :--- | :--- | :--- |
| `/login` | Sign in | Anyone signed out | S1 |
| `/onboarding/details` | Your details (step 1 of 2) | New students; also the start of re-verify | S2 |
| `/onboarding/photos` | ID card photos (step 2 of 2) | Students who finished step 1; rejected students re-uploading | S3 |
| `/pending` | Waiting for approval | `PENDING` students who have sent their photos | S4 |
| `/rejected` | Photos not accepted | Students whose ID was rejected (`REVOKED`) | S11 |
| `/reverify` | Access ended — time to re-check your ID | `EXPIRED` students | S13 |
| `/book` | Book a court (home) | Approved students | S5, S6, S7, S8 (mobile); SD1, SD2 (desktop) |
| `/my-bookings` | My bookings | Students | S9, S10 |
| `/profile` | Profile & rules | Students | S12 |

1. **`/login` — Sign in:** AU logo, one sentence on what the app does, and **Continue with Google** (`@ahduni.edu.in` only).
2. **`/onboarding/details` — Your details:** progress bar; programme and admission-year dropdowns; name and email pre-filled from Google. Staff never see onboarding.
3. **`/onboarding/photos` — ID card photos:** tips first (all 4 corners, text readable, no glare), front and back photo tiles with done / not-done states, client-side HEIC conversion and compression (if conversion fails, the server converts HEIC/HEIF itself), and the consent line: "I agree that AU sports staff can keep these photos to confirm who I am. They are never shown to other students."
4. **`/pending` — Waiting for approval:** timeline (Sent → Sports office checks, usually within 1 working day → You can book) and "We'll email you".
5. **`/rejected` — Photos not accepted:** quotes the staff reason, gives fix tips, and one button back to `/onboarding/photos`.
6. **`/reverify` — Access ended:** "Time to re-check your ID", the date access ended, that everyone renews their ID check every N months (the Booking rules period, `settings.verification_validity_months` on `GET /me`, 6 by default — [ADR-012](../05-decisions/ADR-012-six-month-renewal.md)), what happened to future bookings, and one button into a pre-filled re-verify flow (`/onboarding/details` → `/onboarding/photos`).
7. **`/book` — Book a court:** sport chips; the daily quota in words ("You can book 2 more today"); mobile court cards with a 3-column time grid, desktop courts × times board with a right rail (my booking today, key of what the times mean, rules). Past times folded under "Show earlier times". Tapping a slot opens the confirm sheet (mobile) or dialog (desktop); success shows "You're in!" with Invite friends and a 3-minute Undo toast. If the last spot goes while confirming, "Sorry, that spot just went" and the grid refreshes in place. Polls ~15 s.
   - **Deep link:** `/book?sport=<id>&venue=<id>&start=<iso>` (from Invite friends) opens that sport with that slot highlighted. A signed-out friend signs in first and comes back to the same link; they still confirm their own spot.
8. **`/my-bookings` — My bookings:** Upcoming / Past. Each booking shows court, time and "You + N others", with Invite friends and Cancel (hidden when self-cancellation is off). Cancel opens "Cancel your spot?" ("Yes, cancel my spot" / "Keep my spot").
9. **`/profile` — Profile & rules:** name, email, programme, admission year, verification status and expiry date ("Your ID check is valid until …", then "Everyone renews their ID check every 6 months. We'll email you a reminder before yours ends.", with the period from `settings.verification_validity_months` on `GET /me`; 6 when it is missing or not a whole number from 1 to 60), the booking rules in plain sentences, and Sign out.

**Routing rules (students)**
- After sign-in a student goes to the first page that applies: `/onboarding/details` → `/onboarding/photos` → `/pending` / `/rejected` / `/reverify` → `/book`.
- Students who are not approved can still open `/book` to look at times, but cannot book; a banner links back to their status page.
- Students who open any `/admin/*` URL are sent to `/book`.

## 2. Staff Pages
Staff roles: **Super admin**, **Reception admin**, **View only** ([permissions.md](../03-architecture/permissions.md)). Staff do not book courts, do not upload IDs and never expire; after sign-in they land on `/admin`, and student pages send them there too. Pages a role can't use are **hidden** from its navigation; opening one by URL shows "You don't have access to this page" with a link to Home, and the API refuses the request.

| Route | Page name (nav label) | Super admin | Reception admin | View only | Screens |
| :--- | :--- | :--- | :--- | :--- | :--- |
| `/admin` | Home | Yes | Yes | Yes (no action buttons) | AD1, AD10, AM1 |
| `/admin/today` | Today | Yes | Yes | See only | AD2, AD11, AM2, AM3, AM12 |
| `/admin/verifications` | ID checks | Yes* | Yes* | — | AD3, AM4, AM5, AM6 |
| `/admin/blocks` | Block courts | Yes | Yes (decided 2026-12-12, #72; frontend #147) | — | AD4, AM7, AM8, AM9 |
| `/admin/history` | History & export | Yes | Yes | Yes (view + download) | AD9 |
| `/admin/venues` | Courts & spots | Yes | — | — | AD7, AM11 |
| `/admin/programs` | Programmes | Yes | — | — | (no wireframe yet) |
| `/admin/staff` | Staff & roles | Yes | — | — | AD5, AD6 |
| `/admin/settings` | Booking rules | Yes | — | — | AD8 |
| `/admin/audit` | Activity log | Yes | — | — | (no wireframe yet) |
| `/admin/more` | More (mobile menu) | Yes | Yes | Yes | AM10 |
| `/admin/help` | Help & how-to | Yes | Yes | Yes | (no wireframe yet) |

\* ID checks is shown to the roles listed in the `id_approver_roles` setting (default: Super admin and Reception admin).

**Navigation**
- **Desktop sidebar:** Home, Today, ID checks, Block courts, then a "More" group: History & export, Courts & spots, Programmes, Staff & roles, Booking rules, Activity log, Help & how-to, Sign out — each filtered by role.
- **Mobile bottom tabs:** Super admin — Home, Today, IDs, Block, More. Reception admin — Home, Today, IDs, Block, More (Block added by #72, #147). View only — Home, Today, History, More. "More" opens `/admin/more`, which lists the remaining pages the role can see, plus Sign out.

1. **`/admin` — Home:** task-first. **"Needs you now"** cards, each with one button: IDs waiting, games starting soon, upcoming blocks (a card appears only if the role can act on it). Then today's numbers as stat tiles, each with a plain-language subtitle. A dismissable "New here?" hint for first-time staff. Reception admin (AD10, AM1) and View only see the same layout minus what their role can't do. The pending-ID count polls.
2. **`/admin/today` — Today:** the live view of today's games (replaces the v1 `/admin/live`). Desktop: courts × hours board with the current hour labelled "Now"; cells show "3/4" plus a segmented bar; clicking a cell opens the roster panel (players, a No-show button per player once `no_show_after_mins` have passed — frees the spot but does not restore quota — undo toast, "1 spot free" row, and "Cancel booking…" as a quieter action: it needs a reason, sets `CANCELLED_BY_ADMIN`, restores quota, and queues an email with that reason; a released in-progress spot is re-offered only if `walk_in_cutoff_mins` remain). Mobile: Now / Next / Later tabs with a list of games; tapping a game opens the roster bottom sheet. View only sees the same board and rosters with no buttons and the View-only sentence. Polls ~10 s.
   - Not shown in the v2 wireframes: the optional manual booking on behalf of a student (PRD FR-15). If it is built, it belongs on this page as a secondary action for roles that can manage bookings.
3. **`/admin/verifications` — ID checks:** the waiting queue, one student at a time: both photos side by side with what the student typed, a 3-point checklist, the date approval gives ("If approved, access lasts until 13 Jun 2027 (6 months from today)", with **Change** for a one-off date — ADR-012; programme length plays no part), "Approve ID" and "Reject…" (5 reasons with a preview of the message the student will read). Keyboard shortcuts A / R / → on desktop; the next student opens after approving. Mobile: Front / Back tabs, big Approve / Reject buttons kept apart, no swipe-to-approve. **Approve several at once** shows photo thumbnails, a reminder to look at the photos first, the date everyone approved can book until (approval date + `verification_validity_months`, 6 by default), and the exact count on the button; a student who sent new photos since being looked at is named and stays ticked to look again, while the rest of the batch is approved. A searchable list of all students by status (Waiting, Approved, Rejected, Expired, Expiring soon) is used to correct programme / year, set or extend the expiry date, revoke access (which cancels the student's confirmed bookings that have not ended, restores quotas, and emails them), and — Super admin only — delete ID photos on the student's request (an approved or waiting student is reset to `PENDING` and sent back to onboarding — an approved student's confirmed bookings with `end_time > now_ist` are cancelled, quotas restored and cancellation emails queued; a rejected or expired student keeps that status and just loses the photos). The waiting queue only shows students whose photos are on file. Empty queue: "No IDs waiting — you're all caught up".
4. **`/admin/blocks` — Block courts:** list of upcoming, repeating and past blocks; edit a single block or the whole series; remove. **New block** asks three plain questions — which courts, when (start/end time, first day, repeat on weekdays until a date, at most ~6 months), and the reason students will see — then a clash check lists how many bookings and students will be cancelled and emailed before saving ("Block & cancel 5 bookings"); if the block overlaps another block on the same court, the check names it and saving is disabled until the time is changed. Mobile: 3-step wizard (courts → when → reason & check).
5. **`/admin/history` — History & export:** filterable, paginated booking history (student, sport, court, date, status) with per-student summaries (bookings, cancellations, no-shows), monthly usage charts (totals, by court, hour and day of week, peak and quiet hours, court use %, active and new students), and **Download spreadsheet** (CSV / Excel `.xlsx`).
6. **`/admin/venues` — Courts & spots:** add, rename, open or close sports and courts; each court is a **Whole court** (capacity 1 — no capacity is entered for now, #61): the Whole court / Shared spots choice and the players-per-slot stepper are hidden, and **Add a court** sends no capacity, so the court gets the default `1` (#152); per-sport quota and slot-length overrides. A court with a capacity above 1 from before (only in development data) shows it read-only ("Shared spots · 4 players per time slot"). Closing a court (or a whole sport) hides it from new bookings **and cancels its future bookings**, so switching it to Closed first warns how many bookings will be cancelled and students emailed — like the block clash check — with the button naming the outcome ("Close court & cancel 3 bookings"). A court can't be added or reopened while its sport is closed: the page says "This sport is closed. Open the sport first, then add or reopen its courts."
7. **`/admin/programs` — Programmes:** add, rename or deactivate the programmes students pick from (no duration — expiry is a fixed 6-month renewal, ADR-012).
8. **`/admin/staff` — Staff & roles:** staff list with role tags; change role or remove. **Add staff member** (AD6): AU email + one of 3 role cards (role name, "Best for …", "Can …", "Can't …"), View only pre-selected, button repeats the choice ("Add as View only"); granting Super admin asks once more. The last Super admin can't be removed or demoted. Staff added here get their role on first Google sign-in.
9. **`/admin/settings` — Booking rules:** every rule written as a sentence with its value in a pill ("Each student can book up to [2 times] a day"). Under ID approval: who approves IDs (`id_approver_roles`), "Approved access lasts [6 months]" (`verification_validity_months`, the same for everyone, after which they renew — ADR-012; there is no academic-year end date and no "Not set yet" value) and the reminder before access ends. Includes `no_show_after_mins`. A sticky save bar appears only when something has changed.
10. **`/admin/audit` — Activity log:** searchable log of every staff change — who, what, when, before and after.
11. **`/admin/more` — More:** mobile menu page with the "More" group links the role can see, plus Sign out. On desktop the same links are in the sidebar.
12. **`/admin/help` — Help & how-to:** short how-to notes for common staff tasks.

## 3. Route Changes from v1
| v1 route | v2 route |
| :--- | :--- |
| `/onboarding` | `/onboarding/details` + `/onboarding/photos`, plus the new `/pending`, `/rejected` and `/reverify` status pages |
| `/admin/live` | `/admin/today` ("Today") |
| `/admin/analytics` | `/admin/history` ("History & export"; monthly charts moved here from Home) |
| `/admin/audit-logs` | `/admin/audit` ("Activity log") |
| — | `/admin/staff`, `/admin/more`, `/admin/help` (new) |

Role changes move from ID checks to Staff & roles. These are page routes only; API paths are listed in [api-design.md](../03-architecture/api-design.md).
