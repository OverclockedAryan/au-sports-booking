# API Error Handling Standard
All API errors return `{ "error_code": "...", "message": "..." }`. Two standard optional keys may be added: `"details"` (an object, only when the error carries structured data — e.g. `422 VALIDATION_ERROR` field errors) and `"request_id"` (on all `5xx` errors, e.g. `SERVER_ERROR` and `SERVICE_UNAVAILABLE`, so the person can quote it to support; see [logging.md](./logging.md)). The readiness probe `GET /api/v1/health` is the one documented extension: on `503 SERVICE_UNAVAILABLE` it adds top-level `"status": "unavailable"` and `"checks": {"database": "error"}` alongside `{error_code, message, request_id}` so its shape matches the `200` probe payload ([api-design.md](../03-architecture/api-design.md#health--auth)). Every response, success or error, also carries the `X-Request-ID` header. The backend `ErrorCode` enum (`app/core/errors.py`) holds exactly the codes listed below; a unit test parses this list so the two cannot drift.

- `401 UNAUTHENTICATED` — Missing/expired session
- `403 DOMAIN_RESTRICTED` — Non-`@ahduni.edu.in` account (also returned when a Super admin tries to add a non-AU email as staff)
- `403 ACCOUNT_UNVERIFIED` — Status is `PENDING`, `REVOKED`, or `EXPIRED`, student onboarding incomplete, or booking date after `verified_until`
- `403 CSRF_FAILED` — Missing or mismatched `X-CSRF-Token` header, or disallowed `Origin`
- `403 FEATURE_DISABLED` — Action disabled in `system_settings` (e.g., `enable_self_cancellation = false`)
- `403 FORBIDDEN` — Generic permission refusal outside the staff role matrix: a student calling any staff-only (`/admin/*`) endpoint
- `403 FORBIDDEN_ROLE` — A signed-in staff member's role lacks the permission for this endpoint ([permissions.md](../03-architecture/permissions.md)): a staff member trying to book or upload an ID card, a View only user calling any change, a Reception admin creating blocks or changing rules, courts, programmes, or staff, or a role not in `id_approver_roles` using ID checks
- **`FORBIDDEN` vs `FORBIDDEN_ROLE`:** `FORBIDDEN_ROLE` is returned only to staff accounts (Super admin, Reception admin, View only) whose role lacks the permission, while `FORBIDDEN` is the generic 403 for any other caller refused by a permission check, such as a student calling a staff-only endpoint.
- `404 NOT_FOUND` — The booking, user, staff member, sport, court, block, or ID card image does not exist or is not the caller's to see (a student cancelling another student's booking gets `404`, not `403`, so ids cannot be probed); also returned for an unknown API path
- `400 INVALID_WINDOW` — Outside configured operating hours, advance booking window, or `< walk_in_cutoff_mins` remaining
- `400 CANCELLATION_WINDOW_CLOSED` — Self-cancellation attempted on a non-`CONFIRMED` booking (including one already marked `NO_SHOW`), at/after `start_time` when outside the 3-minute `created_at` grace window (including when cutoff is `0`, and after `end_time`), `< self_cancel_cutoff_mins` before `start_time` outside that window, or when a concurrent staff `CANCEL`/`NO_SHOW` on the same booking won
- `400 INVALID_OVERRIDE` — Invalid `NO_SHOW`, `UNDO_NO_SHOW`, or `CANCEL` transition for current booking status/time (e.g., undo after the slot has ended, a staff cancel with a missing or blank reason, or a concurrent self-cancel or staff action on the same booking won)
- `400 NO_SHOW_TOO_EARLY` — No-show marked before `start_time + no_show_after_mins`
- `400 INVALID_SETTINGS` — Invalid `system_settings` payload (e.g., `opening_time >= closing_time`, negative cutoffs, or `id_approver_roles` without `super_admin` or with a role other than `super_admin` / `reception_admin`)
- `400 INVALID_ONBOARDING` — User is already `APPROVED`, missing/inactive program, implausible admission year, or storage consent not given; also returned when staff try to approve a student (or extend an `EXPIRED` student back to `APPROVED`) who has no ID photos on file
- `400 VERIFICATION_EXPIRY_REQUIRED` — Approval attempted with no configured expiry limit and no `verified_until` provided
- `400 INVALID_BLOCK_RANGE` — Recurring block span exceeds `max_block_series_days` or matches no dates
- `400 INVALID_ID_CARD_FILE` — Missing, unsupported format (`JPEG`/`PNG`/`WebP`/`HEIC`/`HEIF` only, as detected by Pillow — never the client `Content-Type`), or oversized (`> 5 MB`) ID card photo, or a file that fails to decode or exceeds the pixel limit (decompression-bomb guard — [security.md](./security.md))
- `409 QUOTA_EXCEEDED` — Daily booking quota (per sport or per court) or `max_courts_per_day` already reached
- `409 ALREADY_BOOKED_THIS_SLOT` — The student already holds a spot in this slot (one spot per student per slot)
- `409 SLOT_FULL` — Every spot in the slot is taken (the last spot went between viewing and confirming), or an undo no-show finds no free spot
- `409 SLOT_UNAVAILABLE` — Slot is closed by an admin block, the court or its sport is inactive (rechecked under the booking locks), or the time is no longer a bookable slot; also returned when a new or edited admin block overlaps an existing block on that court
- `409 SPORT_INACTIVE` — A court is added (`POST /admin/venues`) or reopened (`PATCH /admin/venues/{id}` with `is_active = true`) under a sport that is inactive (closed)
- `409 DUPLICATE_RESOURCE` — Duplicate unique resource name (e.g., `sports.name`, `programs.name`, or a court name within one sport)
- `409 ALREADY_STAFF` — The email already belongs to a staff member
- `409 LAST_SUPER_ADMIN` — The change would remove or demote the last Super admin (including demoting or removing yourself when you are the last one)
- `429 RATE_LIMITED` — Too many requests in a short time (booking, cancellation, no-show, sign-in, or upload throttles), whether from the API or from Nginx (`limit_req_status 429`, returned as the same JSON body — see [security.md](./security.md))

**Framework-level codes** (raised by the exception handlers rather than by business rules):
- `405 METHOD_NOT_ALLOWED` — The path exists but does not accept this HTTP method
- `422 VALIDATION_ERROR` — The request body, path, or query failed schema validation. `message` is "Some details are not valid." and `details` is `{"errors": [{"loc": [...], "msg": "...", "type": "..."}]}` — only `loc`, `msg`, and `type`; Pydantic's `input` and `ctx` are always dropped because they echo user input such as emails and file names. A framework `HTTPException` with `401`, `403`, `404`, `429`, or `503` uses `UNAUTHENTICATED`, `FORBIDDEN`, `NOT_FOUND`, `RATE_LIMITED`, or `SERVICE_UNAVAILABLE`; any other framework `4xx` uses this code (status kept). New code raises `ApiError` with a documented code instead of `HTTPException`.
- `503 SERVICE_UNAVAILABLE` — A dependency the request needs (e.g., the database) is temporarily unreachable
- `500 SERVER_ERROR` — Unexpected internal error. The body is always the generic "Something went wrong. Please try again." plus `request_id`; exception text, stack traces, and database details are never returned (the traceback is logged at `ERROR` under the same request ID). Any other framework `5xx` keeps its status code with this code (a framework `503` uses `SERVICE_UNAVAILABLE`). Exceptions raised after a response has already finished (such as failing `BackgroundTasks`) are still logged once at `ERROR` with `request_id` and swallowed rather than re-raised to outer ASGI wrappers or the server.

**Database errors are mapped, never returned raw.** PostgreSQL `exclusion_violation` (`23P01`) can only come from the `admin_blocks` overlap constraint (bookings no longer have an exclusion constraint) and maps to `409 SLOT_UNAVAILABLE`. `unique_violation` (`23505`) is mapped by constraint name: `uq_bookings_venue_start_user` → `409 ALREADY_BOOKED_THIS_SLOT`, `uq_bookings_venue_start_spot` → `409 SLOT_FULL`, and any other unique constraint (e.g., `sports.name`, `programs.name`, `uq_venues_sport_id_name`) → `409 DUPLICATE_RESOURCE` ([database.md](../03-architecture/database.md)). Anything else is logged and returned as a generic `500` without database details.

## UI Copy for Errors
The UI never shows the raw `error_code`. It shows one plain sentence that says what happened and what to do next, and keeps the person on the same screen when they can fix it there.

| Code | What the UI says | What the UI does |
| :--- | :--- | :--- |
| `SLOT_FULL` (booking) | "Sorry, that spot just went." | Closes the confirm sheet, refetches `GET /slots`, and keeps the student on the same screen (same sport and date) with the grid updated, so they can pick another time. No restart. |
| `SLOT_FULL` (undo no-show) | "That spot has been taken, so the no-show can't be undone." | Refetches the roster. |
| `ALREADY_BOOKED_THIS_SLOT` | "You already have a spot at this time." | Refetches `GET /slots` (the slot now shows "You're in") and offers My bookings. |
| `QUOTA_EXCEEDED` | "You've used all your bookings for today." | Refetches quota and slots; the slots show "Limit reached". |
| `SLOT_UNAVAILABLE` | "This time is closed now." (adds the block reason when there is one) | Refetches `GET /slots`. |
| `SLOT_UNAVAILABLE` (saving a block) | "This overlaps another block on the same court. Change the time or edit that block." | Keeps the block form open with the entered values. |
| `NO_SHOW_TOO_EARLY` | "You can mark a no-show from 5:10 PM, 10 minutes after the start." (real time and `no_show_after_mins`) | Normally avoided: the No-show button only appears from `no_show_allowed_from`. |
| `FORBIDDEN_ROLE` | "You don't have access to this. Ask a Super admin if something needs fixing." | Normally never seen, because the UI hides what a role can't use. If it appears, refetch `GET /me` (the role may have just changed) and leave the page. |
| `FORBIDDEN` | "You don't have access to this page." | Sends the person back to their home screen (`/book` for students). |
| `LAST_SUPER_ADMIN` | "You can't remove the last Super admin. Make someone else a Super admin first." | Keeps the Staff & roles page as it was. |
| `ALREADY_STAFF` | "This person is already on the staff list." | Keeps the form open. |
| `DUPLICATE_RESOURCE` | "That name is already used. Pick a different name." | Keeps the form open. |
| `SPORT_INACTIVE` | "This sport is closed. Open the sport first, then add or reopen its courts." | Keeps Courts & spots as it was (the court stays closed or is not added). |
| `NOT_FOUND` | "We couldn't find that. It may have been cancelled or removed." | Refetches the list the person came from. |
| `RATE_LIMITED` | "Too many tries. Please wait a few seconds and try again." | Re-enables the button after a short pause. |
