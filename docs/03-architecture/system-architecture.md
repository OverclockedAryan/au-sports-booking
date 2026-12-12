# System Architecture

## High-Level Flow
- **Hosting:** Ahmedabad University's own VM/server (details pending — see [Open Items](../06-open-items.md)). Everything is free, open-source software; there are no paid cloud services, Redis, or Celery.
- **Docker Compose:** Orchestrates `nginx` (React SPA), `api` (FastAPI + Uvicorn), `worker` (email outbox sender + daily jobs), `db` (PostgreSQL 16), and a one-shot `migrate` service with one-command startup and `json-file` log rotation (`max-size: "10m"`, `max-file: "3"`) on all services. Development adds a `mailpit` service so no real email is sent. The base `docker-compose.yml` is production-like (no source-code bind mounts — only the read-only PostgreSQL init scripts are mounted; only `nginx` publishes a port); `docker-compose.override.yml` is loaded automatically in development and adds `mailpit`, backend hot reload, the development seed, and `127.0.0.1`-bound ports for `api` and `db`. `migrate`, `api` and `worker` share one image (`au-sports-backend:local`, non-root uid 10001, no entrypoint script); only `api` mounts the `id_cards` volume, plus `migrate` in development, where the dev seed writes placeholder ID photos there.
- **Start-up order:** `db` healthy → `migrate` → `api` and `worker` → `nginx`.
  1. `db` becomes healthy when `pg_isready` answers over TCP. On a fresh volume the image first runs `deploy/postgres/init/01-roles.sh`, which creates the owner and app roles ([security.md](../04-engineering/security.md#database-roles)); that first-boot server listens on the Unix socket only, so the TCP check cannot pass early.
  2. `migrate` (`depends_on: db: condition: service_healthy`, `restart: "no"`) runs `alembic upgrade head && python -m app.seed` (development: `python -m app.seed --dev`) as the **owner role** (`MIGRATION_DATABASE_URL`) and exits. Both steps are idempotent, so every `docker compose up` re-runs them safely.
  3. `api` and `worker` start only after `migrate` exits 0 (`depends_on: migrate: condition: service_completed_successfully`) and connect as the **least-privilege app role** (`DATABASE_URL`). Each service's `environment:` names only the variables it needs, so the owner and superuser passwords never reach these long-running containers.
  4. `nginx` waits for `api` to be healthy.
- **Nginx Reverse Proxy & HTTPS:** Serves compiled React SPA (`dist/`) on `/` and proxies `/api/*` to Uvicorn with `client_max_body_size 15M;` (required for `2 x 5 MB` ID card uploads) and `limit_req` rate limiting on API/upload endpoints. Production terminates HTTPS (AU certificate or Let's Encrypt — to be confirmed) as required by Google sign-in and `COOKIE_SECURE=true`.
- **FastAPI Backend (Python 3.13 + Uvicorn + Alembic):** Stateless REST API (scales by adding Uvicorn workers) enforcing `@ahduni.edu.in` sign-in, CSRF, IST business rules from `system_settings`, verification expiry, and role-based access for students and the three staff roles (Super admin, Reception admin, View only), checked against the database on every request ([permissions.md](./permissions.md)). ID card uploads are re-encoded to WebP with Pillow and written to `ID_CARD_STORAGE_DIR` on a persistent Docker volume; they are deleted 6 months after the student's access ends (planned job, #151), or earlier when a Super admin deletes them on the student's request ([ADR-006](../05-decisions/ADR-006-id-card-storage.md), [ADR-011](../05-decisions/ADR-011-data-retention.md)). Migrations and the seed are not run by the API: the one-shot `migrate` service runs them as the owner role before the API starts (see Start-up order).
- **Worker (same image, `python -m app.worker`):** A single process that sends queued emails from `email_outbox` with retries and throttling, and runs the daily IST expiry reminder, expiry sweep, ID-card orphan-file sweep and (planned, #151) 6-month personal-data deletion jobs ([booking-engine.md §6](./booking-engine.md)). Jobs use PostgreSQL advisory locks, so an accidental second worker is harmless.
- **PostgreSQL 16 & Backups:** Stores settings, programs, users (students and staff), sports, venues (each with a per-court `capacity` of players per slot, which is `1`, whole court, for every venue for now), bookings (one row per player's spot), admin blocks, audit logs, and the email outbox. Shared-capacity courts are protected by a `SELECT ... FOR UPDATE` lock on the venue row in every booking transaction (taken after the student's `users` row `FOR NO KEY UPDATE` and the parent `sports` row `FOR SHARE`, always in that order, so different courts of one sport book in parallel) plus partial unique indexes on `bookings`; the `admin_blocks` overlap constraint uses `btree_gist` ([database.md](./database.md), lock order in [booking-engine.md §3](./booking-engine.md)). Three database roles keep the running services least-privileged: the `postgres` superuser (init script, backups, manual operations only), an owner role for migrations and the seed, and an app role for the API and worker that can read and write rows but never change the schema ([security.md](../04-engineering/security.md#database-roles)). Scheduled `pg_dump` backups (cron/volume snapshot) alongside `ID_CARD_STORAGE_DIR` volume backups protect student records and booking history.
- **Email (temporary team Gmail account over SMTP, for now):** Sent from a team-controlled Gmail account with an App password (Mailpit in development; sender in `app/services/email/smtp.py`, #145) (decided #82, 2026-12-12; the request to AU IT for an official sender account is skipped). Moving to an AU mailbox later is a change to the `SMTP_*` environment variables only, with no code change. Caveats: a consumer mailbox allows far fewer emails a day than Workspace (lower `EMAIL_DAILY_LIMIT`, #154), and mail from a non-AU address may land in spam for `@ahduni.edu.in` recipients. Emails are written to `email_outbox` in the same transaction as the change that triggers them, so none are lost on a restart ([ADR-005](../05-decisions/ADR-005-email-outbox.md)).
- **Frontend (React 19 SPA):** Student pages and staff pages (under `/admin/*`, with navigation and actions hidden per role) in one app. TanStack Query handles all API calls, caching, and 10–15 s polling of live views (no WebSockets — [ADR-007](../05-decisions/ADR-007-polling-tanstack-query.md)).

## Repository Layout
```text
au-sports-booking/
├── backend/            # FastAPI app (uv), Alembic migrations, pytest
├── frontend/           # React + Vite app (pnpm), Vitest, Playwright
├── deploy/             # nginx config, PostgreSQL init scripts, compose overrides, backup scripts
├── docs/
├── docker-compose.yml
└── .github/workflows/  # CI
```

## Architecture Diagrams
- [Entity-Relationship Diagram](./assets/er-diagram.svg) — the nine tables with their columns, keys and main constraints, as in [database.md](./database.md)
- [Sequence Diagram](./assets/sequence-diagram.svg) — a student booking a spot, a Super admin's block with preemption and the email outbox, and a staff no-show with undo ([booking-engine.md §2–§4](./booking-engine.md))
- [Class & Service Diagram](./assets/class-diagram.svg) — routers, services and worker jobs, repositories, and the role → permission map ([permissions.md §4](./permissions.md))

### How to update the diagrams
The SVGs are generated from the Mermaid sources next to them in `docs/03-architecture/assets/` (`er-diagram.mmd`, `sequence-diagram.mmd`, `class-diagram.mmd`). Edit the `.mmd` file, never the `.svg`, then re-export from that folder with mermaid-cli and Mermaid pinned to the versions the current files were made with (the first run downloads a headless Chromium):

```bash
cd docs/03-architecture/assets
npx -p @mermaid-js/mermaid-cli@12.2.0 -p mermaid@12.4.1 mmdc -i er-diagram.mmd -o er-diagram.svg -b white
npx -p @mermaid-js/mermaid-cli@12.2.0 -p mermaid@12.4.1 mmdc -i sequence-diagram.mmd -o sequence-diagram.svg -b white
npx -p @mermaid-js/mermaid-cli@12.2.0 -p mermaid@12.4.1 mmdc -i class-diagram.mmd -o class-diagram.svg -b white
```

When you upgrade either version, update it in all four places (this section and the comment at the top of each `.mmd`) and re-export all three diagrams. Commit each `.mmd` together with its `.svg`, in the same PR as the doc change it reflects. Every source sets `htmlLabels: false` (plain SVG text, which GitHub displays reliably) and a fixed `handDrawnSeed`, so on the same machine a re-export with these versions gives the same file. Another OS or other installed fonts can shift the layout slightly, so always open the new SVG and check it by eye before committing. The Markdown docs stay the source of truth: when a diagram and a doc disagree, the doc wins and the diagram is redrawn.
