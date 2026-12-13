# Audit & Application Logging
- **Application Logs:** Structured JSON logs in IST (`Asia/Kolkata`) written to stdout for Uvicorn/FastAPI requests, worker jobs (expiry sweep counts, reminders queued, orphaned ID card files removed), failed post-commit ID photo deletes, and email send failures (`email_outbox.last_error` is also kept in the DB). Format and rules are below.
- **Database Audit Trail (`audit_logs`):** Every staff mutation (user approval/revocation, `verified_until` extension, program/year correction, ID photo deletion (on request, and the planned 6-month personal-data deletion job, #151 — counts only, no PII), staff added / role changed / removed, block create/edit/delete, manual booking, no-show and undo no-show, staff cancellation of a player's booking, sport/venue/program CRUD including court capacity changes, and `system_settings` updates including `no_show_after_mins` and `id_approver_roles`) writes an immutable row to `audit_logs` (`actor_id`, `action_type`, `target_type`, `target_id`, `details`, `created_at`) in the same transaction as the change, via `add_audit_log()`. The `trg_audit_logs_append_only` trigger rejects every `UPDATE` and `DELETE` on the table, for every role ([database.md](../03-architecture/database.md#append-only-audit-log), which also lists the action and target values). For these changes `details` records the before and after values, and only what is needed (never ID photo paths, tokens, cookies or whole user rows); operating-schedule changes record the complete before/after operating hours and `effective_at`, so historical utilization can reconstruct each day's operating windows. Viewable by Super admins only, on the Activity log page via `GET /api/v1/admin/audit-logs`.

### Writing audit rows (`app/services/audit.py`)
Every service that makes a staff mutation calls `record_audit()` in the same session and transaction as the change, after the change and before the commit. It flushes but never commits, so the change and its row commit or roll back together.

```python
from app.services.audit import AuditAction, AuditTarget, changed_fields, record_audit

old, new = changed_fields(
    {"capacity": venue.capacity}, {"capacity": payload.capacity}
)
venue.capacity = payload.capacity
await record_audit(
    session,
    actor=staff,                      # None for a system action (CLI, worker)
    action=AuditAction.VENUE_UPDATED,
    target_type=AuditTarget.VENUE,
    target_id=venue.id,
    before=old,
    after=new,
    extra={"reason": "court resurfaced"},
)
await session.commit()
```

- `details` is `{"before": ..., "after": ..., **extra, "request_id": ...}`. `request_id` comes from the request context (`X-Request-ID`) and is left out outside a request; `extra` may not use `before`, `after` or `request_id`.
- `before` / `after` hold only the fields that changed (`changed_fields(before, after)` returns that pair). The exception is an operating-schedule change in `system_settings`: pass the complete before/after operating hours and `effective_at` (in `extra`). `PATCH /admin/settings` (`app/services/admin_settings.py`) does this whenever `opening_time` or `closing_time` changes: both times go in `before` and `after` as `"HH:MM"`, even if only one changed, and `effective_at` is the save time; a request that changes nothing writes no row ([api-design.md](../03-architecture/api-design.md)).
- Values are converted to JSON: dates and times as ISO 8601, datetimes in IST, UUIDs as strings, enums as their value.
- Redaction: never pass tokens, cookies, file contents or ID card file paths. Keys that name a secret or an ID photo path make `record_audit()` raise `ValueError` before anything is written. Record the state instead: `{"photos": "present"}` / `{"photos": "deleted"}`.
- Bulk operations call `record_audit_batch(session, actor=..., action=..., target_type=..., entries=[AuditEntry(target_id, before, after), ...])`: one row per affected target, all with the same `details.batch_id` (a UUID). Bulk approval (`POST /admin/users/bulk-approve`, #41) is the exception: it runs the single-approval path for each student, so each approved student gets the same `ID_APPROVED` row a single approval writes, plus `details.bulk = true` and the request's shared `details.batch_id`; the Activity log reads those rows as bulk approvals. `ID_BULK_APPROVED` stays in the list below (values are never removed) but nothing writes it.
- `target_label=` (also on `AuditEntry`; 1–200 characters, stored as `details.target_label`) is what the Activity log shows for the target. Pass it **only when the action deletes the target row** — a deleted block (`BLOCK_DELETED`, e.g. "Badminton Court 1 · 12 Dec, 8:00 AM to 12:00 PM"), an unused staff invitation that `DELETE /admin/staff/{id}` removes (its email) — because the log can no longer look the name up. Otherwise leave it out: the log reads the current name from the live row, so a rename or a personal-data deletion (ADR-011) reaches old entries too. Never pass a student's name: audit rows can never be edited. `extra` may not set it.
- `actor=None` writes `actor_id = NULL` (a system action such as `STAFF_BOOTSTRAPPED` or `SUPER_ADMIN_GRANTED_CLI`).
- Actions (`AuditAction`, `app/models/enums.py`; add new ones there): `ID_APPROVED`, `ID_BULK_APPROVED`, `ID_REJECTED`, `ACCESS_REVOKED`, `VERIFICATION_UPDATED`, `ID_PHOTOS_DELETED`, `STAFF_BOOTSTRAPPED`, `SUPER_ADMIN_GRANTED_CLI`, `STAFF_ADDED`, `STAFF_ROLE_CHANGED`, `STAFF_REMOVED`, `BLOCK_CREATED`, `BLOCK_UPDATED`, `BLOCK_DELETED`, `BOOKING_MANUAL_CREATED`, `BOOKING_NO_SHOW`, `BOOKING_NO_SHOW_UNDONE`, `BOOKING_CANCELLED_BY_STAFF`, `SPORT_CREATED`, `SPORT_UPDATED`, `VENUE_CREATED`, `VENUE_UPDATED`, `PROGRAM_CREATED`, `PROGRAM_UPDATED`, `SETTINGS_UPDATED`. Targets (`AuditTarget`): `user`, `booking`, `admin_block`, `block_series`, `system_settings`, `sport`, `venue`, `program`.
- Every `POST` / `PUT` / `PATCH` / `DELETE` route under `/api/v1/admin` declares the actions it writes with `openapi_extra=audit_actions(AuditAction.X, ...)` (`app/api/audit.py`, checked against the OpenAPI document; it shows up in OpenAPI as `x-audit-actions`). `tests/unit/test_audit_route_metadata.py` fails if one is missing.
- Only `add_audit_log()` builds `AuditLog` rows, and only `record_audit()` and the dev seed call it; nothing issues `insert` / `update` / `delete` on the model or raw SQL that writes `audit_logs`. `tests/unit/test_audit_log_writes.py` scans `app/` for this and checks that `/api/v1/admin/audit-logs` has no write route.

### Reading the Activity log
`GET /api/v1/admin/audit-logs` (Super admins only; contract in [api-design.md](../03-architecture/api-design.md#history--activity-log)) is served by `app/services/activity_log.py`. For each row it looks up the target's label from the live row (one query per target type on the page, `app/repositories/audit_targets.py`), writes a one-line `summary` and masks `details` (secret-named keys, ID photo paths and JWT-looking strings become `"[REDACTED]"`). Nothing in this path logs `details`, names or the search text; a template that fails logs only the action and the exception class.

Summaries come from the template table `TEMPLATES` in `app/services/audit_summaries.py`: one function per `AuditAction` (a unit test fails if an action has none), reading `details` defensively so a missing key or an odd value only drops that part of the sentence. `{actor}` is the actor's name, else email, else "System" for a system action; `{target}` is the label. Times are 12-hour IST, no trailing full stop. What each action reads:

| Action | Sentence (details used) |
| :--- | :--- |
| `ID_APPROVED` / `ID_BULK_APPROVED` | "{actor} approved {target}'s ID (can book until 11 Jun 2027)" (`after.verified_until`); a bulk approval (an `ID_APPROVED` row with `details.bulk = true`, #41, or an `ID_BULK_APPROVED` row) reads "{actor} approved {target}'s ID (bulk approval, can book until 11 Jun 2027)" |
| `ID_REJECTED` / `ACCESS_REVOKED` | "{actor} rejected {target}'s ID: photo blurry or dark" / "… revoked {target}'s access: …" (`reason_code` in plain words; the free-text `reason` stays in `details`) |
| `VERIFICATION_UPDATED` | "{actor} updated {target}'s access end date (can book until …)" (changed keys of `before`/`after` in plain words) |
| `ID_PHOTOS_DELETED` | "{actor} deleted {target}'s ID photos" |
| `BOOKING_NO_SHOW` / `BOOKING_NO_SHOW_UNDONE` / `BOOKING_CANCELLED_BY_STAFF` / `BOOKING_MANUAL_CREATED` | "{actor} marked Riya Shah as no-show (Badminton Court 1, 11 Dec, 4:00 PM)" / "undid the no-show for …" / "cancelled …'s booking (…)" / "booked a spot for … (…)" (student, court and time from the live booking) |
| `BLOCK_CREATED` / `BLOCK_UPDATED` / `BLOCK_DELETED` | "{actor} blocked Badminton Court 1 on 12 Dec, 8:00 AM to 12:00 PM for "WSP" (3 bookings cancelled)" (`reason` and `affected_bookings_count`, top level or in `after`; a series reads "from 15 Dec to 9 Jun (repeating)") / "changed the block on …" / "removed the block on …" |
| `SETTINGS_UPDATED` | "{actor} changed booking rules: opening time and closing time" (changed keys in the words and order of the Booking rules page; a key with the same value in `before` and `after`, such as the time that stayed put in a schedule change, is not named; `effective_at` ignored) |
| `SPORT_CREATED` / `SPORT_UPDATED` | "{actor} added the sport Badminton" / "closed Badminton (5 bookings cancelled)", "reopened …", "renamed … to …", "changed Badminton's daily limit" |
| `VENUE_CREATED` / `VENUE_UPDATED` | "{actor} added Badminton Court 1 (4 players per slot)" / "changed Badminton Court 1 from 2 to 4 players per slot", "closed …", "reopened …", "renamed … to …" |
| `PROGRAM_CREATED` / `PROGRAM_UPDATED` | "{actor} added the programme BTech" (adds "(hidden from sign-up)" when `after.is_active` is `false`) / "renamed … to …", "turned off the programme …", "turned on the programme …" (`before.name` / `after.name`, `after.is_active`; the programme's current name from the live row) |
| `STAFF_ADDED` / `STAFF_ROLE_CHANGED` / `STAFF_REMOVED` | "{actor} added {target} to staff as View only" / "changed {target}'s role from View only to Reception admin" / "removed {target} from staff (was View only) and deleted the unused invitation" |
| `STAFF_BOOTSTRAPPED` / `SUPER_ADMIN_GRANTED_CLI` | "{target} became a Super admin at first sign-in (SUPER_ADMIN_EMAILS)" / "{target} was made a Super admin from the command line" |
| anything else | "{actor} did {action_type} on {target_type} {target_id}" |

The issues that will start writing the actions not written yet (no-show and undo #56, staff cancel #57, block preemption #58, blocks #64/#65, courts & sports #66, programmes #67, booking rules #69, ID checks #41/#42/#44) should check their `details` against this table and extend the template and its test when they need more than it reads (for example `affected_bookings_count` on a block or a closure, `target_label` on `BLOCK_DELETED`).

## Application log format
The API (`create_app()` in `app/main.py`) and the worker (`python -m app.worker`) both call `configure_logging(level)` from `app/core/logging.py`: stdlib `logging`, one JSON object per line on stdout, no extra dependency. The `uvicorn` and `uvicorn.error` loggers use the same formatter; Uvicorn's own access log is turned off (run it with `--no-access-log`; the `uvicorn.access` logger is also disabled in code) in favour of `app.access` below.

| Field | Meaning |
| :--- | :--- |
| `ts` | ISO 8601 time in IST, always ending in `+05:30` |
| `level` | `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL` |
| `logger` | Logger name, e.g. `app.access`, `app.core.errors`, `uvicorn.error`, `app.worker` |
| `msg` | The log message (JWT-looking strings masked) |
| `request_id` | The request's ID (see below); present for every line written while handling an HTTP request |
| `exc` | Formatted traceback, only when an exception is logged (`stack` likewise for `stack_info=True`); without messages when a database error is involved (see below) |
| other keys | Any `extra={...}` fields the caller passed, after redaction |

### Request IDs
`RequestIdMiddleware` (`app/core/request_id.py`, pure ASGI, outermost middleware) reuses an incoming `X-Request-ID` when it matches `^[A-Za-z0-9._-]{8,64}$` and otherwise generates `uuid4().hex`. Nginx applies the exact same regex in its `map $http_x_request_id $req_id` (falling back to Nginx's 32-hex `$request_id`), so Nginx and API logs always share one sanitized ID and `$req_id` is safe to include in Nginx JSON error responses. The ID is stored in a `ContextVar`, added to every log line, and returned in the `X-Request-ID` header on every response, errors included. `5xx` error bodies (`SERVER_ERROR`, `SERVICE_UNAVAILABLE`) also contain `"request_id"` ([error-handling.md](./error-handling.md)).

### Access log (`logger="app.access"`)
One line per HTTP request, at `INFO` (`DEBUG` for the health checks `/api/v1/health` and `/api/v1/health/live`), with:
- `method` — HTTP method
- `route` — the matched route template, e.g. `/api/v1/bookings/{booking_id}`, or `unmatched`; **never** the raw URL and never the query string, because `q=` searches contain names and emails
- `status` — response status code
- `duration_ms` — time spent handling the request
- `client_ip` — first `X-Forwarded-For` hop when it parses as an IP address, else the socket peer. Nginx sets `X-Forwarded-For` to `$remote_addr` only (never appending to a client-sent value), so a client cannot choose the logged IP; if another proxy is ever put in front of Nginx, configure `set_real_ip_from` there (decided 12 Dec 2026). Client IP is personal data under the DPDP Act, so it only goes to short-retention application logs
- `user_id` — the signed-in user's UUID when auth (`get_current_user`) has put one on `request.state.user_id`; never email or name

Middleware order: request ID (outermost) → access log → security headers ([#31](https://github.com/falakshah18/au-sports-booking/issues/31), not built yet) → CORS → unhandled-exception catch → CSRF → routes. A request refused by the CSRF check never reaches routing, so its access line has `route` `unmatched` and `status` `403`; the CSRF middleware also logs a `WARNING` "CSRF check failed" with `method`, `reason` and, for a refused origin only, the shape-checked `origin` (at most 100 characters) ([auth.md](../03-architecture/auth.md#csrf-and-origin-checks)).

Google sign-in (`POST /auth/google`) writes one "Google sign-in" line per attempt on `app.services.auth` with an `outcome` (`ok` with `user_id`, `role` and `new_user`; `invalid_token`, `email_unverified`, `domain_restricted`; or `google_unavailable` at `ERROR`), never the token, the claims or the email ([auth.md](../03-architecture/auth.md)). A successful sign-in also puts the new `user_id` on its `app.access` line.

### Nginx logs (`deploy/nginx/nginx.conf`)
- `access_log` uses `json_access` (`escape=json`) with `time_iso8601`, `remote_addr`, `request_method`, `uri` (`$uri` only — **never** `$request_uri` or query strings, cookies, or `Authorization` headers), `status`, `request_time`, `upstream_response_time`, and the validated `req_id`.
- `error_log` is set to `crit` (with `log_not_found off;`): Nginx's `error`-level messages (`limit_req` 429, `client_max_body_size` 413, upstream 502/503/504, `deny all` 403, missing files) automatically append `request: "METHOD /path?query HTTP/1.1"`, which would otherwise leak query-string PII (`q=`, emails) into container logs. `json_access` still records every status code, `$uri`, and `req_id`.

### No personal data or secrets
- Never log request or response bodies, cookies, `Authorization` / `X-CSRF-Token` headers, Google ID tokens, JWTs, names, or personal email addresses — log `user_id` (UUID) instead. The sole intentional exception is the public service sender `SMTP_FROM` in the startup `safe_summary()` log line (not personal data or a credential), which lets operators confirm the active sender mailbox on boot.
- Never log an ID card storage path (`users.id_card_front_path` / `id_card_back_path`) together with a user id or name: the random path is what keeps a photo file from being linked to a person ([security.md](./security.md)).
- As a safety net, a redaction filter masks any `extra` key whose name contains `password`, `secret`, `token`, `authorization`, `cookie`, `csrf`, `id_token`, `jwt`, or `email` (also inside nested dicts), and masks JWT-looking strings (`eyJ...`) in messages, values, and tracebacks. The filter is not a licence to pass such data — it only limits the damage of a mistake.
- **Database errors are logged without their text.** The text of a database error can quote row values: PostgreSQL's `DETAIL:  Key (email)=(...) already exists.` and SQLAlchemy's `[SQL: ...]` / `[parameters: ...]` sections. Two layers keep them out of the logs when such an error ends up as a logged `500`:
  - the app engine (`create_engine()` in `app/db/session.py`, and the Alembic engine) sets `hide_parameters=True`, so bound values are never put into the error text; and
  - `JsonFormatter` checks the logged exception, its `__cause__` / `__context__` chain and, for an exception group (`TaskGroup`, anyio), every member with its own chain. If any of them is a SQLAlchemy `DBAPIError` or an asyncpg `PostgresError`, it keeps the traceback frames (file, line, function and source line) and replaces **every** message in the chain with `module.Type: [message hidden] sqlstate=23505 constraint=uq_users_email` (SQLSTATE and constraint name from `app.db.errors.sqlstate()` / `constraint_name()`, when known).
- **Validation errors are logged without their input.** A Pydantic `ValidationError` or FastAPI `ResponseValidationError` (an endpoint returned data its response model rejects, answered `500`) quotes the input it rejected, which can be a whole request or response body. `JsonFormatter` treats them like database errors: every message in the chain is dropped and the error is summarised as `module.Type: [message hidden] errors=2 phone (int_parsing), seats (int_parsing)` (the first ten errors; a location part that is not an index or a plain field name, such as an unexpected key sent by the client, is shown as `?`). Other exceptions keep their message.
- **Support:** error screens show the request ID. When someone reports a problem, support asks for that ID and searches the logs for it, so no personal data needs to be logged to trace a request.
