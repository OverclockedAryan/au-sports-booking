# User Flows

## Flow 1: First-Time Student Registration & Approval
1. Student signs in with their `@ahduni.edu.in` Google account.
2. FastAPI creates a `User` record (`status = PENDING`, `full_name` from Google OAuth) and routes the student to `/onboarding`. Staff skip onboarding: an email listed in `SUPER_ADMIN_EMAILS` becomes `super_admin`, and an email a Super admin has already added on Staff & roles gets the role chosen there (Flow 7).
3. Onboarding has two steps with a progress bar: the student gives (a) **Front & Back photos of their AU ID card** (after short photo tips), (b) **year of enrollment** (admission year, with an optional informational expected graduation year) and (c) **programme** (name and email are pre-filled from Google), and ticks the terms and storage consent. (d) A phone number is **unconfirmed (?)** and not asked for now — open question. There is no enrollment-number input. Faculty and staff use the same flow. The server converts the photos to compressed WebP.
4. The student sees a waiting screen (`/pending`) with a timeline — Sent → Sports office checks (usually within 1 working day) → You can book — and "We'll email you". They can view live slot availability while booking remains disabled until verification.
5. A staff member who approves IDs checks the photos (Flow 5). On approval the system sets `verified_until` to approval date + 6 months (the approver can override it). Status becomes `APPROVED`, booking unlocks immediately, and an approval email is queued.
6. If the ID is rejected, the student sees a screen (`/rejected`) quoting the staff reason with tips to fix it and one button back to the photo step. Re-uploading returns them to `PENDING`.

## Flow 2: Booking a Spot (Same Day)
1. Approved student opens `/book` (during configured operating hours, default `08:00–20:00` IST) and sees how many bookings they have left today, in words ("You can book 1 more today"). The grid auto-refreshes every 10–15 seconds.
2. Student picks a sport chip. Each court shows its times with a word and an icon: "2 left" with a dot meter, "1 left" (only when true), Full, You're in, Closed (with the block reason), Limit reached, or Over. Whole-court venues show Available or Booked.
3. Student taps an open time. A confirm sheet (mobile) or dialog (desktop) repeats the court, the time, and how full it is ("2 of 4 booked"), with pre-computed times (e.g. "Arrive by 2:10 PM", "Cancel free until 1:30 PM") and how much of today's quota it uses. The student confirms.
4. FastAPI locks the student's `users` row, the sport's `sports` row and the court's `venues` row in that order (`FOR NO KEY UPDATE`, `FOR SHARE`, `FOR UPDATE`; only bookings for the same court wait for each other), validates all rules under those locks (including verification and `booking_date <= verified_until`, the sport and court still being active, no existing spot for this student in the slot, quota, and fewer `CONFIRMED` bookings than the court's `capacity`), assigns the lowest free spot number, and confirms the booking in under 300ms.
5. The student sees **"You're in!"** with an **Invite friends** button and a 3-minute **Undo** toast (the self-cancel grace window).

**If the last spot just went:** If another student takes the last spot between viewing and confirming, the API returns `409 SLOT_FULL`. The UI shows "Sorry, that spot just went", refreshes the grid straight away, and keeps the student on the same screen so they can pick another time — no restart.

**Inviting friends:**
1. On the success screen, the student taps **Invite friends**. The phone's share sheet opens (Web Share API); where that isn't available, the link is copied instead.
2. The link points to that exact slot: `/book?sport=<id>&venue=<id>&start=<iso>`.
3. A friend opens the link and signs in. If they are approved, `/book` opens on that court and time, and they book **their own** spot — their own quota and ID verification apply. If they are not verified yet, they go through Flow 1 first. If the slot has filled up in the meantime, it shows Full.
4. The inviting student never sees friends' names in the slot — only the count ("You + 2 others").

## Flow 3: Admin WSP / Team Training Block with Preemption
1. A Super admin or Reception admin opens **Block courts** and answers three questions: which courts; when (start and end time, first day, and optionally repeat on weekdays such as Mon/Wed/Fri until a date, up to ~6 months), e.g. `16:00–17:30` for WSP / Sonia ma'am's training; and the reason students will see. On mobile this is a 3-step wizard (courts → when → reason & check).
2. A clash check lists how many students and bookings the block affects before saving.
3. The person blocking confirms ("Block & cancel 5 bookings"). Every overlapping booking — all spots in each affected slot — is cancelled, each student's quota is restored, and a cancellation email with the block reason is queued for every affected student.

## Flow 4: Verification Expiry & Renewal
1. A daily job (≈00:05 IST) queues a reminder email for students whose `verified_until` is `expiry_reminder_days` away (default 30).
2. When `verified_until` passes, the job sets `verification_status = EXPIRED` and transitions each remaining `CONFIRMED` booking dated after it to `CANCELLED_BY_ADMIN` with reason `VERIFICATION_EXPIRED`; quotas are restored and no cancellation email is sent on the expiry day. The student can still view the grid but cannot book; they see a "Time to re-check your ID" screen (`/reverify`) with the date and what happened to their bookings.
3. Every student (faculty and staff included) renews every 6 months. The student re-checks their ID through a pre-filled re-verify flow (`/onboarding/details` → `/onboarding/photos`, updating programme/year if needed), **accepts the terms and conditions again** → `PENDING` → an ID approver (Reception admin or Super admin) re-approves (new `verified_until`).
4. Alternatively, an ID approver extends `verified_until` directly from **ID checks** (e.g., repeated or gap year), returning the student to `APPROVED`.

## Flow 5: Staff ID Check (Approve or Reject)
1. A staff member whose role is in `id_approver_roles` (default Reception admin + Super admin) opens **ID checks** (`/admin/verifications`). If nobody is waiting, it says "No IDs waiting — you're all caught up".
2. On desktop the first waiting student opens with both ID card photos side by side (click to zoom) next to what the student entered, and a 3-point checklist: real AU ID card; name matches; programme & year match. The approver corrects the programme or year if needed.
3. **Approve:** The approver clicks **Approve ID**. The system sets `verified_until` 6 months ahead (the approver can change it), the student becomes `APPROVED`, an approval email is queued, and the next waiting student opens automatically. Keyboard shortcuts: **A** approve, **R** reject, **→** next.
4. **Reject:** The approver clicks **Reject…** and picks one of five reasons — blurry or dark photo; not an AU ID card; name doesn't match; programme/year doesn't match; or other, with a short message. A preview shows exactly what the student will read. The button names the outcome ("Reject and tell Aarav"). The student becomes `REVOKED` and a revocation email with the reason and a re-upload link is queued; the next student opens.
5. **On mobile:** one student at a time, with Front / Back tabs and large Approve and Reject buttons kept well apart (no swipe-to-approve).
6. **Approve several at once:** The approver selects students from a list with photo thumbnails, sees a reminder to look at the photos first, and confirms with a button showing the exact count (e.g. "Approve 12 students"). Everyone approved gets approval date + 6 months (`verification_validity_months`, ADR-012), or the one date the approver typed for the batch. A student who sent new photos after the approver looked, or who is no longer waiting (someone else approved or rejected them), is not approved and is named for follow-up; the rest of the batch is still approved.
7. Every approval, rejection, and correction is audit-logged.

## Flow 6: Staff Marks a No-Show (with Undo)
1. A Reception admin (or Super admin) opens **Today** (`/admin/today`). On desktop it is a courts × hours board with the current hour labelled "Now" and each slot showing how full it is (e.g. "3/4" with a segmented bar); on mobile it lists the games for one hour at a time (Now / Next / Later).
2. They open a slot. A roster panel (desktop) or bottom sheet (mobile) lists each player's name, programme, admission year, initials, and status, plus a "1 spot free" row when spots remain.
3. Once the slot has started and at least `no_show_after_mins` (default 10) have passed, they tap **No-show** next to the player who hasn't turned up.
4. That booking becomes `NO_SHOW`. Its spot is freed for other students for the rest of the slot (subject to the walk-in cutoff), the player's quota is **not** restored, no email is sent, and the action is audit-logged. Other players keep their spots. An **Undo** toast appears.
5. If they marked the wrong player, they tap **Undo** (any time while the slot is still running). The booking returns to `CONFIRMED`; if the freed spot has already been booked by someone else and the slot is now full, the undo is refused.
6. To cancel a booking instead (e.g. the student asked the desk), they use the quieter **Cancel booking** action: a non-empty reason is required and is stored on the booking, the student is emailed that same reason, and their quota is restored. If the slot is already running, the freed spot is re-offered only while `walk_in_cutoff_mins` remain.
7. A View only user sees the same board and roster, with no buttons.

## Flow 7: Super Admin Adds a Staff Member
1. A Super admin opens **More → Staff & roles** (`/admin/staff`) and clicks **Add staff member**.
2. They enter the person's `@ahduni.edu.in` email.
3. They pick one of three role cards — Super admin, Reception admin, View only — each showing "Best for …", "Can …", and "Can't …". **View only** is pre-selected. The button repeats the choice ("Add as View only", "Add as Reception admin").
4. If they choose Super admin, the app asks once more, naming what the person will be able to change (booking rules, courts & spots, programmes, staff & roles, court blocks).
5. The staff record is created straight away. The first time the person signs in with Google they get that role — no onboarding, no ID upload, no expiry. (If the person already has an account, the new role applies from their next request.)
6. Later, from the same page, the Super admin can change a staff member's role or remove them. The app refuses to remove or demote the last Super admin, including the Super admin removing or demoting themselves.
7. Every add, role change, and removal is audit-logged with who, when, and the before/after role.

## Flow 8: Student Self-Cancellation
1. Student opens **My bookings** (`/my-bookings`) and taps **Cancel** on a `CONFIRMED` booking (the button is hidden when `enable_self_cancellation` is `false`). The "Cancel your spot?" sheet says whether the booking goes back to today's limit, and the student taps **Yes, cancel my spot** (or **Keep my spot**). Straight after booking, the **Undo** toast on the "You're in!" screen does the same during the 3-minute grace window, without the sheet.
2. The API accepts the cancel when `now_ist < start_time` and `start_time - now_ist >= self_cancel_cutoff_mins` (default 30 minutes), or within the 3-minute `created_at` grace window while `now_ist < end_time` (covers a walk-in misclick made mid-slot).
3. On success the booking becomes `CANCELLED_BY_USER`, the student's daily quota is restored, and the freed spot is re-offered only if `end_time - now_ist >= walk_in_cutoff_mins`. Other players in the slot keep their spots. Attempts outside both windows, or on a booking staff have already marked `NO_SHOW` or cancelled (including at the same moment — only one change to a booking can win), return `400 CANCELLATION_WINDOW_CLOSED`.
