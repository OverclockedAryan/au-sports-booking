# Audit & Application Logging
- **Application Logs:** Structured JSON logs in IST (`Asia/Kolkata`) written to stdout for Uvicorn/FastAPI requests, worker jobs (expiry sweep counts, reminders queued, orphaned ID card files removed), failed post-commit ID photo deletes, and email send failures (`email_outbox.last_error` is also kept in the DB). Format and rules are below.
- **Database Audit Trail (`audit_logs`):** Every staff mutation (user approval/revocation, `verified_until` extension, program/year correction, ID photo deletion, staff added / role changed / removed, block create/edit/delete, manual booking, no-show and undo no-show, staff cancellation of a player's booking, sport/venue/program CRUD including court capacity changes, and `system_settings` updates including `no_show_after_mins` and `id_approver_roles`) writes an immutable row to `audit_logs` (`actor_id`, `action_type`, `target_type`, `target_id`, `details`, `created_at`) in the same transaction as the change, via `add_audit_log()`. The `trg_audit_logs_append_only` trigger rejects every `UPDATE` and `DELETE` on the table, for every role ([database.md](../03-architecture/database.md#append-only-audit-log), which also lists the action and target values). For these changes `details` records the before and after values, and only what is needed (never ID photo paths, tokens, cookies or whole user rows); operating-schedule changes record the complete before/after operating hours and `effective_at`, so historical utilization can reconstruct each day's operating windows. Viewable by Super admins only, on the Activity log page via `GET /api/v1/admin/audit-logs`.

## Application log format
The API (`create_app()` in `app/main.py`) and the worker (`python -m app.worker`) both call `configure_logging(level)` from `app/core/logging.py`: stdlib `logging`, one JSON object per line on stdout, no extra dependency. The `uvicorn` and `uvicorn.error` loggers use the same formatter; Uvicorn's own access log is turned off (run it with `--no-access-log`; the `uvicorn.access` logger is also disabled in code) in favour of `app.access` below.

| Field | Meaning |
| :--- | :--- |
| `ts` | ISO 8601 time in IST, always ending in `+05:30` |
| `level` | `DEBUG`, `INFO`, `WARNING`, `ERROR`, `CRITICAL` |
| `logger` | Logger name, e.g. `app.access`, `app.core.errors`, `uvicorn.error`, `app.worker.__main__` |
| `msg` | The log message (JWT-looking strings masked) |
| `request_id` | The request's ID (see below); present for every line written while handling an HTTP request |
| `exc` | Formatted traceback, only when an exception is logged (`stack` likewise for `stack_info=True`) |
| other keys | Any `extra={...}` fields the caller passed, after redaction |

### Request IDs
`RequestIdMiddleware` (`app/core/request_id.py`, pure ASGI, outermost middleware) reuses an incoming `X-Request-ID` when it matches `^[A-Za-z0-9._-]{8,64}$` (Nginx sends `$request_id`) and otherwise generates `uuid4().hex`. The ID is stored in a `ContextVar`, added to every log line, and returned in the `X-Request-ID` header on every response, errors included. `5xx` error bodies (`SERVER_ERROR`, `SERVICE_UNAVAILABLE`) also contain `"request_id"` ([error-handling.md](./error-handling.md)).

### Access log (`logger="app.access"`)
One line per HTTP request, at `INFO` (`DEBUG` for the health checks `/api/v1/health` and `/api/v1/health/live`), with:
- `method` — HTTP method
- `route` — the matched route template, e.g. `/api/v1/bookings/{booking_id}`, or `unmatched`; **never** the raw URL and never the query string, because `q=` searches contain names and emails
- `status` — response status code
- `duration_ms` — time spent handling the request
- `client_ip` — first `X-Forwarded-For` hop (set by Nginx) when it parses as an IP address, else the socket peer. Client IP is personal data under the DPDP Act, so it only goes to short-retention application logs
- `user_id` — the signed-in user's UUID when auth has put one on `request.state`; never email or name

Middleware order: request ID (outermost) → access log → CORS → unhandled-exception catch → routes.

### No personal data or secrets
- Never log request or response bodies, cookies, `Authorization` / `X-CSRF-Token` headers, Google ID tokens, JWTs, names, or personal email addresses — log `user_id` (UUID) instead. The sole intentional exception is the public service sender `SMTP_FROM` in the startup `safe_summary()` log line (not personal data or a credential), which lets operators confirm the active sender mailbox on boot.
- Never log an ID card storage path (`users.id_card_front_path` / `id_card_back_path`) together with a user id or name: the random path is what keeps a photo file from being linked to a person ([security.md](./security.md)).
- As a safety net, a redaction filter masks any `extra` key whose name contains `password`, `secret`, `token`, `authorization`, `cookie`, `csrf`, `id_token`, `jwt`, or `email` (also inside nested dicts), and masks JWT-looking strings (`eyJ...`) in messages, values, and tracebacks. The filter is not a licence to pass such data — it only limits the damage of a mistake.
- **Support:** error screens show the request ID. When someone reports a problem, support asks for that ID and searches the logs for it, so no personal data needs to be logged to trace a request.
