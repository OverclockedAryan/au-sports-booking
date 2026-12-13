# Core React Components (v2)

> All server data flows through **TanStack Query** hooks (`useQuery` / `useMutation`). Mutations invalidate the queries they affect (a booking invalidates the slot grid, the quota line and My bookings), and live views poll with `refetchInterval` (10–15 s). Styling uses the tokens in [design-system.md](./design-system.md); screen IDs (S…, SD…, AD…, AM…) refer to [wireframes.md](./wireframes.md).
>
> Role-dependent UI reads one shared permission map (role → capabilities, mirroring [permissions.md](../03-architecture/permissions.md)). Anything a role can never use is **hidden, not disabled**. The API enforces the same rules.

## 1. App Shell & Navigation
| Component | Purpose | Key props / states | Used in |
| :--- | :--- | :--- | :--- |
| `<AppHeader>` | AU-red bar with the white AU logo, app name, avatar; staff also see their role tag. | `user`, `role` | All screens |
| `<StudentNav>` | Book (`calendar-plus`), My bookings (`calendar-check`), Profile (`circle-user`). Bottom tabs on mobile, top bar on desktop. | `active` | S5, S9, S12, SD1 |
| `<StaffNav>` | Role-aware nav. **Desktop sidebar:** Home, Today, ID checks, Block courts, then a "More" group (History & export, Courts & spots, Programmes, Staff & roles, Booking rules, Activity log, Help & how-to, Sign out). **Mobile bottom tabs:** Super admin — Home, Today, IDs, Block, More; Reception admin — Home, Today, IDs, Block, More; View only — Home, Today, History, More. Items the role can't use are left out. | `role`, `active` | AD1–AD11, AM1–AM12 |
| `<RoleTag>` | Role name + icon: Super admin (`shield-check`), Reception admin (`user-check`), View only (`eye`, gold). | `role` | Header, AD5, AD6 |
| `<ViewOnlyBanner>` | Permanent one-sentence notice for View only users: "You can view bookings and reports but can't make changes. Ask a Super admin if something needs fixing." | — | AD11, AM12 |

## 2. Student Booking
| Component | Purpose | Key props / states | Used in |
| :--- | :--- | :--- | :--- |
| `<SportChips>` | One chip per active sport; selected chip in AU Red. Scrolls sideways on mobile. | `sports`, `selectedId` | S5, SD1 |
| `<QuotaLine>` | Daily quota in words: "You can book 2 more today" / "You've used your 2 bookings today". Refetched after every booking or cancel. | `used`, `limit` | S5, SD1 |
| `<SlotButton>` | One time slot. Shows time, the state word and the spots meter. States: `open`, `last`, `full`, `mine`, `blocked`, `limit`, `past` (from the API) and `selected` (client). Whole-court venues show "Available" / "Booked". Server-authoritative IST time only (never the device clock). | `start`, `end`, `state`, `capacity`, `bookedCount`, `spotsLeft`, `blockReason`, `isMine`, `myBookingId`, `selected`, `onSelect` | S5, S6, S8, SD1, SD2 |
| `<SpotsMeter>` | Dot meter: one dot per spot, filled = taken. Decorative (`aria-hidden`); the text says the same thing. | `capacity`, `taken` | Inside `<SlotButton>`, S6, S9 |
| `<CourtCard>` | Mobile: court name, type ("Shared spots · 4 per slot" or "Whole court" with `land-plot`), and a 3-column grid of `<SlotButton>`s. Past times folded behind "Show earlier times". | `venue`, `slots` | S5, S8 |
| `<CourtsTimesBoard>` | Desktop student board: courts as columns, times as rows, each cell a `<SlotButton>`. Past rows folded. | `venues`, `slots` | SD1 |
| `<BookingRail>` | Desktop right rail: my booking today, a key of what the slot states mean (`<SlotKey>`), and the main rules in one line each. | `myBookings`, `settings` | SD1 |
| `<ConfirmBookingSheet>` | "Book your spot?" Bottom sheet on mobile, dialog on desktop. Repeats court, time and fullness ("2 of 4 booked"), and shows pre-computed times: "Arrive by 2:10 PM…", "Cancel free until 1:30 PM", "This uses 1 of your 2 bookings today". One primary button that starts with a verb. | `slot`, `venue`, `quota`, `settings` | S6, SD2 |
| `<SlotTakenNotice>` | Handles `409 SLOT_FULL`: "Sorry, that spot just went". Refetches the grid and keeps the student on the same screen — no restart. | `onRetry` | S8 |
| `<BookingSuccess>` | "You're in!" screen with court and time, `<InviteFriendsButton>`, and an `<UndoToast>` for the 3-minute grace window. | `booking` | S7 |
| `<InviteFriendsButton>` | Shares a deep link to the exact slot (`/book?sport=<id>&venue=<id>&start=<iso>`). Uses the **Web Share API** where available, otherwise copies the link and confirms "Link copied". Each friend books their own spot. | `sportId`, `venueId`, `start` | S7, S9 |
| `<BookingCard>` | One booking in My bookings: sport, court, time, "You + 2 others", and actions (Invite friends, Cancel). Upcoming / Past split by `<SegmentedControl>`. | `booking` | S9 |
| `<CancelSpotSheet>` | "Cancel your spot?" Explains whether the booking is given back to today's limit. Buttons: "Yes, cancel my spot" / "Keep my spot". Hidden when self-cancellation is turned off. | `booking`, `settings` | S10 |

## 3. Feedback & Overlays
| Component | Purpose | Key props / states | Used in |
| :--- | :--- | :--- | :--- |
| `<BottomSheet>` | Mobile modal sheet: title, close button (`x`, with `aria-label`), focus trap, Esc to close, returns focus. Desktop renders the same content as a dialog. | `open`, `title`, `onClose` | S6, S10, AM3, AM5 |
| `<ConfirmDialog>` | Confirmation **only for impactful actions that affect students** (cancel a player's booking, block & cancel, close a court or sport, reject an ID, grant Super admin). The destructive button names the outcome ("Block & cancel 5 bookings", "Close court & cancel 3 bookings"); the safe button is equally easy to reach. | `title`, `body`, `confirmLabel`, `cancelLabel`, `tone` | AD4, AD6, AD7, AM9, AM11, S10 |
| `<UndoToast>` | For frequent, reversible actions instead of a confirmation: marking a no-show, and the student's 3-minute self-cancel grace window after booking. Message + "Undo" (`undo-2`). Announced politely to screen readers. The same undo stays available in the roster row or My bookings. | `message`, `onUndo`, `expiresAt` | S7, AD2, AM3 |
| `<Banner>` | Page-level message with icon + text. Tones: info, success, warning, danger. E.g. "Waiting for approval", "Your ID check runs out on 30 June". | `tone`, `title`, `children`, `action` | S4, S5, S11, S13, AD8 |
| `<StatusBadge>` | Small tag with icon + word ("Approved", "Waiting", "Rejected", "Expired", "No-show", "Ends in 12 days"). | `tone`, `label`, `icon` | Lists and rosters |
| `<EmptyState>` | Says what's happening and what to do next ("No IDs waiting — you're all caught up"). Icon, one sentence, optional button. | `icon`, `title`, `action` | S9, AD3, AM4, AD2 |

## 4. Onboarding & Account Status (student)
| Component | Purpose | Key props / states | Used in |
| :--- | :--- | :--- | :--- |
| `<OnboardingStepper>` | Progress bar and "Step 1 of 2" / "Step 2 of 2". | `step` | S2, S3 |
| `<DetailsForm>` | Step 1: programme and admission-year dropdowns; name and email pre-filled from Google (read-only). | `programs`, `defaults` | S2 |
| `<PhotoTips>` | Shown before the upload tiles: all 4 corners visible, text readable, no glare. | — | S3, S11 |
| `<IdPhotoTile>` | Front / back tile (`camera`). States: empty, uploading, done (`circle-check`), error (with reason). Client-side HEIC→JPEG (`heic2any`) and compression (`browser-image-compression`); JPEG / PNG / WebP / HEIC / HEIF up to 5 MB each. If client-side conversion fails, the HEIC/HEIF photo is uploaded as it is and the server converts it (`pillow-heif` fallback), so iPhone users are never blocked. | `side`, `file`, `status` | S3, S11, S13 |
| `<ConsentCheckbox>` | Required: "I agree that AU sports staff can keep these photos to confirm who I am. They are never shown to other students." | `checked` | S3 |
| `<StatusTimeline>` | Waiting screen: Sent → Sports office checks (usually within 1 working day) → You can book, plus "We'll email you". | `status` | S4 |
| `<RejectedNotice>` | Quotes the staff reason, gives fix tips, and one button back to the photos step. | `reason` | S11 |
| `<ReverifyNotice>` | "Time to re-check your ID": expiry date, that everyone renews their ID check every N months (`verification_validity_months` from `GET /me` settings, 6 by default; "every 1 month" for one; 6 if the value is missing or not a whole number from 1 to 60 — [ADR-012](../05-decisions/ADR-012-six-month-renewal.md)), what happened to future bookings, and a button into the pre-filled re-verify flow. | `verifiedUntil`, `cancelledCount` | S13 |

## 5. Staff: Home & Today
| Component | Purpose | Key props / states | Used in |
| :--- | :--- | :--- | :--- |
| `<TaskCard>` | "Needs you now" card with icon, count, one plain sentence and **one button** (e.g. "Check 4 IDs", "See games starting soon", "Review upcoming blocks"). Cards a role can't act on are not shown. | `icon`, `title`, `count`, `actionLabel`, `to` | AD1, AD10, AM1 |
| `<StatTile>` | One number with a label and a plain-language subtitle ("18 bookings today — across all courts"). | `value`, `label`, `subtitle` | AD1, AD10, AD11, AM1 |
| `<NewHereHint>` | Dismissable first-time hint on Home. No slideshow tours. | `onDismiss` | AD1, AD10, AM1 |
| `<CourtsHoursBoard>` | Desktop Today board: courts as rows (grouped by sport), hours as columns, current hour labelled "Now". Each `<BoardCell>` shows "3/4" + segmented bar, "Booked"/"Free" for whole courts, or the block reason. Clicking a cell opens the roster panel. Polls ~10 s. | `venues`, `hours`, `selectedCell` | AD2, AD11 |
| `<GameList>` + `<HourTabs>` | Mobile Today: Now / Next / Later tabs, then one row per game for that hour ("Court 2 · 3/4"). Tap opens the roster sheet. | `hour`, `games` | AM2, AM12 |
| `<RosterPanel>` / `<RosterSheet>` | Who's playing: avatar initials, name, programme, admission year, status. Per player: **No-show** (`user-x`) once the slot has started and `no_show_after_mins` (default 10) have passed — before that the row shows the time it becomes available. After marking, an `<UndoToast>` and an "Undo no-show" on the row while the slot is running (refused with `409 SLOT_FULL` if the freed spot has been taken and the slot is full; the row says so). A "1 spot free" row when spots are open. "Cancel booking…" is a quieter secondary action that needs a reason and emails the student. View only: no buttons. Side panel on desktop, bottom sheet on mobile. | `slot`, `players`, `canManage` | AD2, AD11, AM3 |

## 6. Staff: ID Checks
| Component | Purpose | Key props / states | Used in |
| :--- | :--- | :--- | :--- |
| `<IdPhotoViewer>` | Front and back photos side by side (desktop) or Front / Back tabs (mobile), with zoom. Images stream from the admin-only ID card endpoint. | `userId`, `side`, `zoom` | AD3, AM4 |
| `<IdChecklist>` | 3 points to check: real AU ID card; name matches; programme & year match. Shown next to what the student typed (name, programme, year — correctable). | `student` | AD3, AM4 |
| `<IdDecisionBar>` | "Approve ID" (green) and "Reject…" — kept apart on mobile, big buttons, no swipe-to-approve. Desktop shortcuts **A** / **R** / **→**. After approve, the next student opens automatically. | `onApprove`, `onReject`, `onNext` | AD3, AM4 |
| `<ExpiryLine>` | Under the checklist: "If approved, access lasts until 13 Jun 2027 (6 months from today)" with **Change**, which opens a date field for a one-off last day ("you picked this"; from today to 10 years ahead, otherwise the field shows "Pick an expiry date from today to 10 years ahead." and gets focus). The date is always worked out (approval date + `verification_validity_months`, [ADR-012](../05-decisions/ADR-012-six-month-renewal.md)); there is no "Not set yet" state and programme length plays no part. "N months from today" is shown only when the date is exactly that many months after the server's today (end-of-month clamp); otherwise, and before the server date is known, it says "the usual renewal". | `student`, `value`, `editing` | AD3, AM4 |
| `<RejectReasonPicker>` | 5 one-tap reasons: blurry/dark photo; not an AU ID card; name doesn't match; programme/year doesn't match; other (+ short message). Shows a **preview of exactly what the student will read**. Button names the outcome: "Reject and tell Aarav". | `studentName`, `reason`, `message` | AD3, AM5 |
| `<BulkApprove>` | "Approve several at once": photo thumbnails with checkboxes, a reminder to look at the photos first, the date everyone approved can book until ("Everyone you approve can book until 13 Jun 2027 (6 months from today)"), and the exact count on the button ("Approve 12 students"). One-off dates are set one student at a time. If the server skips some students, the rest are still approved: a student who sent new photos after being looked at (`PHOTOS_CHANGED`) is named and stays ticked; any other skip (status changed meanwhile) is silent and the student drops out of the refreshed list; the toast counts `approved_count`. An error keeps every tick. | `students`, `selectedIds` | AM6, AD3 |

## 7. Staff: Block Courts
| Component | Purpose | Key props / states | Used in |
| :--- | :--- | :--- | :--- |
| `<BlockWizard>` | Three plain questions: **which courts**, **when** (start/end time, first day, repeat on weekdays until a date — at most `max_block_series_days`, ~6 months), **reason students will see**. One form on desktop; 3 steps on mobile (courts → when → reason & check). | `step`, `draft` | AD4, AM7, AM8, AM9 |
| `<WeekdayPicker>` | Mon–Sun toggle buttons for repeats. | `value` | AD4, AM8 |
| `<ClashSummary>` | Clash check before saving: how many bookings and students will be cancelled and emailed. The save button repeats the impact ("Block & cancel 5 bookings"); with no clashes it just says "Block courts". If the block overlaps another block on the same court (`block_conflicts` in the preview), the summary names that block — "This overlaps another block on the same court. Change the time or edit that block." — and the save button is disabled (`can_create` / `can_update` is `false`). The same summary is shown before closing a court or sport on Courts & spots ("Close court & cancel 3 bookings"). | `affectedBookings`, `affectedStudents`, `blockConflicts`, `canSave` | AD4, AM9, AD7, AM11 |

## 8. Staff: Settings & Management
| Component | Purpose | Key props / states | Used in |
| :--- | :--- | :--- | :--- |
| `<SettingSentenceRow>` + `<ValuePill>` | Booking rules written as sentences with the value in a pill: "Each student can book up to [2 times] a day", "Approved access lasts [6 months]". Every rule has a value; there are no undecided ("Not set yet") rules since [ADR-012](../05-decisions/ADR-012-six-month-renewal.md). | `setting`, `value` | AD8 |
| `<StickySaveBar>` | Appears only when something has changed: "2 changes" + "Save changes" / "Discard". | `dirtyCount`, `onSave`, `onDiscard` | AD8, AD7 |
| `<Stepper>` | Number input with − / + buttons (48 px), min/max, unit ("4 players", "10 minutes"). | `value`, `min`, `max`, `unit` | AD7, AD8, AM11 |
| `<SegmentedControl>` | 2–3 mutually exclusive options. E.g. "Whole court / Shared spots", "Upcoming / Past", "Now / Next / Later". | `options`, `value` | AD7, AM11, S9, AM2 |
| `<CourtEditor>` | Court name, sport, open/closed. Every court is a Whole court for now (#61): the type (Whole court or Shared spots + capacity `<Stepper>`) is hidden and a new court is created without a capacity, so it gets `1` (#152); a court with a capacity above 1 shows it read-only. Switching a court (or a whole sport) to Closed cancels its future bookings, so before saving it fetches the closure preview and shows a `<ConfirmDialog>` with a `<ClashSummary>`: how many bookings will be cancelled and students emailed, with the button naming the outcome ("Close court & cancel 3 bookings"; "Close court" when there are none). | `venue` | AD7, AM11 |
| `<RolePickerCards>` | 3 radio cards (role name, "Best for …", "Can …", "Can't …"). **View only is pre-selected.** The button repeats the choice ("Add as View only"). Choosing Super admin asks once more, naming what they will be able to change. | `value` | AD6 |
| `<StaffList>` | Staff members with role tag, change role, remove. The last Super admin can't be removed or demoted. | `staff`, `currentUserId` | AD5 |
| `<HistoryTable>` + `<ExportButton>` | Filterable, paginated booking history with per-student summaries; "Download spreadsheet" (CSV / Excel). Monthly usage charts (Recharts) sit above the table. | `filters`, `page` | AD9 |
| `<ProgramsManager>` | Add, rename or hide programmes from sign-up. A programme is only a name: it has no length and does not change how long access lasts ([ADR-012](../05-decisions/ADR-012-six-month-renewal.md)). | `programs` | Programmes page |
| `<AuditLogTable>` | Searchable activity log: who, what, when, before/after. | `filters`, `page` | Activity log page |
