# Wireframes (v2)

The v2 wireframes show shared-capacity courts, the three staff roles, plain-language names and the AU brand. They are the visual reference for [design-system.md](./design-system.md), [components.md](./components.md) and [pages.md](./pages.md).

## 1. Where the Files Are
- **Penpot (live file):** [AU Sports Booking wireframes](https://design.penpot.app/?screen=workspace&team-id=b91b2e38-9f03-8106-8009-1399fa169dd3&file-id=91105550-651e-80c4-8009-1399ff1e7f19). You need to be a member of the Penpot team to open it.
- **Native Penpot file (backup / import):** [`design/penpot/au-sports-booking.penpot`](../../design/penpot/au-sports-booking.penpot).
- **PNG exports:** every screen is exported to [`docs/02-design/wireframes/`](./wireframes/). File names are the screen ID with two digits plus a short name, e.g. `S01-sign-in.png`, `AD02-today-live.png`.

When the Penpot file changes, re-export the affected PNGs and keep this page in step.

## 2. Penpot Pages
| Page | Contents |
| :--- | :--- |
| **A · Brand & components** | Colours, type, AU logo versions, Lucide icons, slot states, buttons and shared components. |
| **B · Student · Mobile** | S1–S13: sign-in, onboarding, booking, my bookings, status screens. |
| **C · Student · Desktop** | SD1–SD2: courts × times board and confirm dialog. |
| **D · Staff · Desktop** | AD1–AD11: Home, Today, ID checks, blocks, staff, courts, rules, history, role variants. |
| **E · Staff · Mobile** | AM1–AM12: the same staff tasks on a phone. |

The older "v1 · …" pages (one booking = whole court, single admin role) are kept only for comparison. Do not build from them.

**Follow-up for design (#149, [ADR-012](../05-decisions/ADR-012-six-month-renewal.md)):** AD03 (ID checks), AD08 (Booking rules) and S13 (Access ended) still show mock text from the old expiry rule — "access lasts until the end of the programme", an academic-year end date, programme lengths and amber "Not set yet" values. The app follows ADR-012 instead: everyone renews every 6 months (`verification_validity_months`), programmes are names only, and nothing about expiry is "Not set yet". Update those frames and their PNGs on the next Penpot pass; until then [pages.md](./pages.md) and [components.md](./components.md) are the reference.

## 3. Screen Inventory

### 3.1 Student · Mobile (page B)
| ID | Name | What it shows | Key UX decision |
| :--- | :--- | :--- | :--- |
| S1 | Sign in | AU logo, one line on what the app does, Continue with Google. | One action only; says up front that AU accounts are needed. |
| S2 | Your details (step 1 of 2) | Progress bar; programme and admission-year dropdowns; name and email from Google. | Onboarding split in two short steps; choose from lists instead of typing; never ask for what Google already gave us. |
| S3 | ID card photos (step 2 of 2) | Photo tips, front / back tiles with done / not-done states, consent line. | Tips **before** the camera (all 4 corners, readable, no glare) to cut rejections; consent in plain words. |
| S4 | Waiting for approval | Timeline: Sent → Sports office checks (usually within 1 working day) → You can book; "We'll email you". | Sets expectations instead of a dead end. |
| S5 | Book a court (home) | Sport chips, quota in words, court cards with a 3-column time grid, "N left" + dot meters, earlier times folded. | Counts only, never other students' names; "1 left" only when true; every state is a word, not just a colour. |
| S6 | Book your spot? (confirm sheet) | Court, time, fullness, "Arrive by 2:10 PM…", "Cancel free until 1:30 PM", "This uses 1 of your 2 bookings today". | Pre-computed times so students don't have to work out the rules. |
| S7 | You're in! | Success, Invite friends, 3-minute Undo toast. | Undo instead of "Are you sure?"; friends get a link and book their own spot. |
| S8 | Someone took the last spot | "Sorry, that spot just went"; the grid refreshes in place. | Explain and stay on the same screen — no restart. |
| S9 | My bookings | Upcoming / Past; court, time, "You + 2 others"; Invite friends, Cancel. | Same counts-only privacy as the grid. |
| S10 | Cancel your spot? (sheet) | Whether the booking is given back to today's limit; "Yes, cancel my spot" / "Keep my spot". | Buttons name the outcome. |
| S11 | Photos not accepted (re-upload) | The staff reason quoted, fix tips, one button back to photos. | Tell students exactly what to fix. |
| S12 | Profile & rules | Details, ID-check expiry date, the booking rules in plain sentences. | Rules in one place, written as sentences. |
| S13 | Access ended (re-verify) | "Time to re-check your ID", the date, what happened to bookings, pre-filled re-verify. | Explains what happened and gives one way forward. |

### 3.2 Student · Desktop (page C)
| ID | Name | What it shows | Key UX decision |
| :--- | :--- | :--- | :--- |
| SD1 | Book a court | Courts × times board (courts as columns) with a right rail: my booking today, key of what the times mean, rules. | Everything needed to decide is visible without leaving the board. |
| SD2 | Book your spot? (dialog) | Same content as S6 in a dialog. | Same words and buttons on every screen size. |

### 3.3 Staff · Desktop (page D)
| ID | Name | What it shows | Key UX decision |
| :--- | :--- | :--- | :--- |
| AD1 | Home — Super admin | "Needs you now" cards (IDs waiting, games starting soon, upcoming blocks), stat tiles, "New here?" hint. | Task-first: each card has one button; numbers second, each with a plain subtitle. |
| AD2 | Today (live) with roster panel | Courts × hours board, "Now" column, "3/4" cells with segmented bars; roster panel with No-show per player, undo toast, "1 spot free", Cancel booking…. | Undo for no-shows; cancelling a player is a quieter action that needs a reason. |
| AD3 | ID checks | Both photos side by side, what the student typed, 3-point checklist, Approve ID / Reject…, shortcuts A / R / →. | Compare in one view; next student opens automatically after approve. |
| AD4 | Block courts (Super admin and Reception admin) | Three questions (which courts, when, reason) and a clash check. | Shows exactly who is affected before saving: "Block & cancel 5 bookings". |
| AD5 | Staff & roles | Staff list with role tags; change role, remove. | Last Super admin can't be removed or demoted. |
| AD6 | Add staff member (role picker) | AU email + 3 role cards ("Best for…", "Can…", "Can't…"). | Least privilege: View only pre-selected; button repeats the choice; Super admin asks once more. |
| AD7 | Courts & spots | Courts per sport; Whole court / Shared spots; capacity stepper; open / closed. | The Whole court / Shared spots choice and the capacity stepper are hidden for now: every court is a whole court (#61, #152). Not drawn yet: switching a court to Closed cancels its future bookings, so it must first warn how many bookings will be cancelled (like the block clash check — see [pages.md](./pages.md)). |
| AD8 | Booking rules | Rules as sentences with value pills; sticky save bar. | Settings readable as plain rules. |
| AD9 | History & export | Filters, booking history, Download spreadsheet. | Export in one click for month-end counts. |
| AD10 | Home — Reception admin | AD1 without what the role can't do (IDs, games starting soon, upcoming blocks; no Setup prompts). | Same layout for every role, minus hidden actions. |
| AD11 | Today — View only | AD2 with no buttons; gold "View only" tag and one plain sentence. | Hide, don't disable; the user always knows why there are no buttons. |

### 3.4 Staff · Mobile (page E)
| ID | Name | What it shows | Key UX decision |
| :--- | :--- | :--- | :--- |
| AM1 | Home — Reception admin | Needs-you-now cards and stat tiles. | Same task-first layout as desktop. |
| AM2 | Today — list of games | Now / Next / Later tabs; one row per game with "3/4". | One hour at a time instead of a wide board. |
| AM3 | Who's playing (game sheet) | Bottom-sheet roster with No-show per player and undo toast. | Big targets; undo, not confirm. |
| AM4 | ID check — one at a time | Front / Back tabs, checklist, big Approve / Reject kept apart. | No swipe-to-approve — approving must be deliberate. |
| AM5 | Reject — pick a reason | 5 one-tap reasons, short message for "other", preview of the student's message. | Staff see exactly what the student will read. |
| AM6 | Approve several at once | Photo thumbnails, reminder to look first, exact count on the button. | Speed for the start of term without skipping the photos. |
| AM7 | Block courts — Super admin and Reception admin | Upcoming and repeating blocks; New block. | List first; "New block" is the one primary button. |
| AM8 | New block — step 2: when? | Start / end time, first day, repeat weekdays until a date. | One question per step. |
| AM9 | New block — step 3: check & confirm | Reason and the clash count; "Block & cancel N bookings". | Impact shown on the button itself. |
| AM10 | More — Super admin | The "More" group links for the role, plus Sign out. | Rare pages tucked away; frequent ones in the tabs. |
| AM11 | Courts & spots — Super admin | Court list with capacity stepper. | Same rules as AD7 (the stepper is hidden for now). |
| AM12 | Today — View only | AM2 with no buttons and the View-only notice. | Same as AD11. |

## 4. Key Screens
The images below are the PNG exports in [`wireframes/`](./wireframes/).

**Student booking (mobile)**

![S05 · Book a court](./wireframes/S05-book-a-court.png)
![S06 · Book your spot? (confirm sheet)](./wireframes/S06-confirm-sheet.png)
![S07 · You're in!](./wireframes/S07-youre-in.png)

**Student booking (desktop)**

![SD01 · Book a court — courts × times board](./wireframes/SD01-book-desktop.png)

**Staff (desktop)**

![AD01 · Home — Super admin](./wireframes/AD01-home-super-admin.png)
![AD02 · Today (live) with roster panel](./wireframes/AD02-today-live.png)
![AD03 · ID checks](./wireframes/AD03-id-checks.png)

**Staff (mobile)**

![AM03 · Who's playing (game sheet)](./wireframes/AM03-game-sheet.png)
![AM04 · ID check — one at a time](./wireframes/AM04-id-check-mobile.png)

## 5. UX Principles Adopted
| Principle | How the wireframes apply it | Sources |
| :--- | :--- | :--- |
| Plain language | Short sentences and everyday words: "Today", "ID checks", "Block courts", "You can book 2 more today". | NN/g [writing for lower-literacy users](https://www.nngroup.com/articles/writing-for-lower-literacy-users/) |
| One primary action per screen; verbs on buttons | One main button per screen; buttons start with a verb; destructive buttons name the outcome ("Reject and tell Aarav"). | GOV.UK [button](https://design-system.service.gov.uk/components/button/), [one thing per page](https://designnotes.blog.gov.uk/2015/07/03/one-thing-per-page/), [form structure](https://www.gov.uk/service-manual/design/form-structure) |
| Undo for frequent actions, confirm only for impact | Undo toasts for no-shows and the 3-minute self-cancel window; confirmation for blocks, cancelling a player, rejecting an ID, granting Super admin. | NN/g [confirmation dialogs](https://www.nngroup.com/articles/confirmation-dialog/) |
| Task-first staff tools | Home starts with "Needs you now", one button per card; numbers second. | DWP Digital and Companies House blogs on staff tools; VA Caseflow (Nava) and Home Office licensing case studies |
| Hide, don't disable, what a role can never use | Role-filtered navigation; View only sees no action buttons, plus a permanent gold tag and one sentence. | Carbon [disabled states](https://carbondesignsystem.com/patterns/disabled-states/); Smashing Magazine [hidden vs disabled](https://smashingmagazine.com/2024/05/hidden-vs-disabled-ux/); Google Docs "View only" |
| Clear role descriptions, least privilege | Role cards with "Best for / Can / Can't"; View only pre-selected. | GitHub [repository roles](https://docs.github.com/en/organizations/managing-user-access-to-your-organizations-repositories/managing-repository-roles/repository-roles-for-an-organization); Google Workspace [prebuilt admin roles](https://support.google.com/a/answer/2405986) |
| Icons always labelled | Every Lucide icon has a visible text label. | NN/g [icon usability](https://www.nngroup.com/articles/icon-usability/) |
| Recognition over recall | Dropdowns in onboarding; a key of slot states on screen; rules as sentences; pre-computed times. | NN/g [recognition vs recall](https://www.nngroup.com/articles/recognition-and-recall/) |
| Progressive disclosure | Past times folded; "Reject…" opens the reasons; rare staff pages under "More". | NN/g [progressive disclosure](https://www.nngroup.com/articles/progressive-disclosure/) |
| Spots left and individual booking | "N left" with a dot meter; each player books their own spot; Invite friends shares a link to the exact slot. | CourtReserve [share link and individual registration](https://intercom.help/courtreserve/en/articles/13214879-public-booking-player-perspective-event-registrations); Playtomic open matches; Momence / Studio Growth spots-left display |
| Attendance roster | Per-player No-show with undo in the roster. | Pike13 [taking attendance](https://help.pike13.com/knowledge/hc/en-us/articles/360029874311-Taking-Confirming-Attendance) |
| Honest scarcity | "1 left" only when it is literally true; no fake urgency. | India's Guidelines for Prevention and Regulation of Dark Patterns, 2023 (Central Consumer Protection Authority) |
| Helpful empty states | Say what's happening and what to do next ("No IDs waiting — you're all caught up"). | NN/g [empty states](https://www.nngroup.com/articles/empty-state-interface-design/) |
| Contextual help, no tours | Dismissable "New here?" hint; no slideshow tours. | NN/g [onboarding tutorials vs contextual help](https://www.nngroup.com/articles/onboarding-tutorials/) |
| Status messages and tags | Banners for waiting / rejected / expiring; tags for statuses and roles. | GOV.UK [notification banner](https://design-system.service.gov.uk/components/notification-banner/), [tag](https://design-system.service.gov.uk/components/tag/) |
| Accessible by default | Tap targets ≥ 44–48 px, body text ≥ 15–16 px, colour never the only signal, WCAG 2.2 AA contrast, keyboard support on desktop. | NN/g [touch targets](https://www.nngroup.com/articles/touch-target-size/); [WCAG 2.2](https://www.w3.org/TR/WCAG22/) ([target size](https://www.w3.org/WAI/WCAG22/Understanding/target-size-minimum.html)) |
| Familiar booking layouts | Sport chips, court cards with time grids, same-day focus. | University of Lincoln Sports Centre app, UC Davis rec app, Strike court booking, Book My Sport case studies |
