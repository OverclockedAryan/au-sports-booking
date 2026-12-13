# AU Sports Booking

A zero-friction, same-day sports facility booking platform for Ahmedabad University students. It replaces manual registration desks and paper registers with real-time court availability and fair-usage limits.

## Overview

Students sign in with their `@ahduni.edu.in` Google account, get verified from their AU ID card (verification expires so graduates lose access), and book a spot on a court. Many courts are shared (e.g. 4 players per badminton slot), so each student books their own spot and can invite friends with a link. Sports-office staff work in three roles — **Super admin**, **Reception admin** and **View only** — to check IDs, run today's games (no-shows), block courts, manage courts and rules, and review history.

## Core Features

- Google OAuth restricted to Ahmedabad University accounts
- Manual student verification with front and back AU ID card uploads, program and admission year, and configurable expiry
- Auto-refreshing (10–15 s polling), BookMyShow-style availability grid
- Same-day booking with configurable advance-window and operating hours
- Configurable daily quota per sport or court
- Shared-capacity courts: players per slot per court, one spot per student, live "N left" counts, invite friends by link
- PostgreSQL venue row lock + partial unique indexes so a slot can never be over-booked
- Three staff roles (Super admin, Reception admin, View only) with a role-aware staff panel
- Per-player no-show marking with undo, and staff cancellation with a reason
- Super admin single and recurring (weekday + date range) court blocking with a clash preview and automatic booking preemption
- Email notifications for approval, revocation, upcoming expiry, and admin cancellations
- Optional student self-cancellation
- Mobile-first student app and a staff panel that works fully on phones and desktops
- Monthly usage analytics and booking history

## Planned Architecture

- **Frontend:** React 19, TypeScript, Vite, Tailwind CSS v4, TanStack Query, React Router, Recharts (`pnpm`)
- **Backend:** Python 3.13, FastAPI, SQLAlchemy 2 (async, `asyncpg`), Uvicorn, Alembic (`uv`)
- **Database:** PostgreSQL 16
- **Auth:** Google sign-in via a GCP OAuth client (no Firebase)
- **Email:** SMTP (a team-controlled Gmail mailbox for now, decision #82) through a PostgreSQL outbox + worker
- **Proxy:** Nginx
- **Deployment:** Docker Compose on Ahmedabad University's VM
- **Testing & CI:** pytest, Vitest, Playwright, GitHub Actions
- **Time zone:** `Asia/Kolkata` (IST)

```text
Browser
  ├── Nginx ── React SPA
  └── /api ── Nginx ── FastAPI ── PostgreSQL ── Worker ── SMTP (AU Workspace)
                         │
                         └── ID card storage (WebP)
```

## Repository Documentation

### Product

- [Product Vision](docs/01-product/vision.md)
- [PRD](docs/01-product/prd.md)
- [Scope](docs/01-product/scope.md)
- [User Personas](docs/01-product/personas.md)
- [User Flows](docs/01-product/user-flows.md)
- [Business Rules](docs/01-product/business-rules.md)

### Design

- [Design System](docs/02-design/design-system.md)
- [Pages](docs/02-design/pages.md)
- [Components](docs/02-design/components.md)
- [Wireframes](docs/02-design/wireframes.md) — Penpot file, screen inventory and PNG exports (`docs/02-design/wireframes/`, native file in `design/penpot/`)
- [Brand assets](docs/02-design/assets/brand/README.md) — official AU logo as SVG

### Architecture

- [System Architecture](docs/03-architecture/system-architecture.md)
- [Database](docs/03-architecture/database.md)
- [Booking Engine](docs/03-architecture/booking-engine.md)
- [Authentication](docs/03-architecture/auth.md)
- [API Design](docs/03-architecture/api-design.md)
- [Permissions](docs/03-architecture/permissions.md)

### Engineering

- [Coding Standards](docs/04-engineering/coding-standards.md)
- [Testing Strategy](docs/04-engineering/testing-strategy.md)
- [Error Handling](docs/04-engineering/error-handling.md)
- [Logging](docs/04-engineering/logging.md)
- [Security](docs/04-engineering/security.md)

### Architecture Decisions

- [ADR Index](docs/05-decisions/README.md)
- [FastAPI, PostgreSQL, and React Stack](docs/05-decisions/ADR-001-fastapi-react-stack.md)
- [Manual ID Card Verification](docs/05-decisions/ADR-002-first-time-manual-verification.md)
- [Verification Expiry](docs/05-decisions/ADR-003-verification-expiry.md)
- [Google Sign-In via GCP (No Firebase)](docs/05-decisions/ADR-004-google-oauth-gcp.md)
- [Email Outbox](docs/05-decisions/ADR-005-email-outbox.md)
- [ID Card Storage](docs/05-decisions/ADR-006-id-card-storage.md)
- [Polling via TanStack Query](docs/05-decisions/ADR-007-polling-tanstack-query.md)
- [Shared-Capacity Courts](docs/05-decisions/ADR-008-shared-capacity-courts.md)
- [Three Staff Roles](docs/05-decisions/ADR-009-staff-roles.md)
- [Brand Assets, Fonts and Icons](docs/05-decisions/ADR-010-brand-assets-fonts-icons.md)

### Open Items

- [Pending Decisions](docs/06-open-items.md)

### Operations

- [Security Scanning](docs/07-operations/security-scanning.md) — dependency, secret and image scanning in CI, Dependabot, repository security settings
- [Security Policy](SECURITY.md) — how to report a vulnerability privately

## Key Defaults

| Setting | Default |
|---|---|
| Booking window | Same-day only |
| Operating hours | 08:00–20:00 IST |
| Slot duration | 60 minutes |
| Daily quota | 1 booking per sport per student |
| Quota scope | Per sport |
| Walk-in cutoff | 15 minutes |
| Self-cancellation | Enabled |
| Verification expiry | 6 months from approval for everyone (`verification_validity_months`, 1–60; ADR-012) — never from programme length or course end; an ID approver may pick a one-off date |
| Expiry reminder | 30 days before |
| Recurring block span | Max 183 days |
| Court capacity | 1 (whole court) for every court; no capacity is entered (decision #61) |
| No-show allowed after | 10 minutes past the start (`no_show_after_mins`) |
| Who approves IDs | Reception admin and Super admin (`id_approver_roles`) |

These values are configurable by Super admins on the Booking rules page, except court capacity: Courts & spots hides that control for now (#152; retiring shared spots is #153).

## Local development

Requires Docker (Docker Desktop with WSL2 on Windows) with Compose v2.

```bash
cp .env.example .env
docker compose up --build
```

| What | URL |
|---|---|
| App (nginx + built SPA) | http://localhost:8080 |
| API docs | http://localhost:8000/api/v1/docs |
| Mailpit (caught emails) | http://localhost:8025 |

`docker-compose.yml` is the production-like base (only nginx publishes a port); `docker-compose.override.yml` is loaded automatically in development and adds Mailpit, backend hot reload (`backend/app` is bind-mounted; restart the worker manually after changes), the development seed, and host ports for the API (`8000`) and database (`5432`), all bound to `127.0.0.1`. To run the base file alone: `docker compose -f docker-compose.yml up --build`.

Start-up order: `db` becomes healthy → the one-shot `migrate` service runs `alembic upgrade head` and the seed as the database **owner role**, then exits → `api` and `worker` start and connect as the least-privilege **app role** (rows only, no schema changes) → `nginx`. On a fresh volume, `db` first runs `deploy/postgres/init/01-roles.sh` to create those roles, plus an `au_sports_test` database that pytest from the host uses as the owner role (the database privilege tests run against `au_sports`; see [backend/README.md](backend/README.md#database-roles)). Each service gets only the `.env` variables it needs (a variable exported in your shell wins over `.env`); see [Database roles](docs/04-engineering/security.md#database-roles).

> **Existing dev volume from before the database roles?** `migrate` will fail because the roles do not exist. Run `docker compose down -v` once to re-create them — **this deletes local data** (the database and uploaded ID photos). The same applies after changing `POSTGRES_*`, `DB_OWNER_*` or `DB_APP_*` in `.env`: the init script only runs on an empty volume.
>
> **`migrate` fails with `password authentication failed` on a new volume?** The init script probably failed on the first boot (for example a missing `DB_*` variable). PostgreSQL runs it only while the data directory is empty, so the restarted `db` comes up healthy but without the roles. Check `docker compose logs db` for `01-roles.sh` errors, fix `.env`, then run `docker compose down -v` (deletes local data) and `docker compose up` again.

Useful commands:

```bash
docker compose logs -f api            # follow API logs
docker compose logs migrate           # migration and seed output of the last start
docker compose run --rm migrate alembic current
docker compose exec db psql -U postgres -c '\du'   # list the database roles
docker compose down                   # stop; keeps the database and ID photos
docker compose down -v                # stop and DELETE the database AND uploaded ID photos
./deploy/nginx/smoke-test.sh          # verify Nginx SPA routing, caching, upload limits, and rate limits against http://localhost:8080
```

Frontend-only work against the dockerised API (Vite proxies `/api` to `localhost:8000`):

```bash
cd frontend && VITE_USE_MOCKS=false pnpm dev
```

## Sample data

Every start runs the seed in the `migrate` service. In every environment, `python -m app.seed` creates the booking-rules row with its defaults, and nothing else: no sports or courts (a Super admin adds the real ones on Courts & spots, each a whole court, decision #61), no programmes and no users (the first Super admin comes from `SUPER_ADMIN_EMAILS` at first sign-in). Re-runs never overwrite what a Super admin changed.

In development, `docker compose up` runs `python -m app.seed --dev` instead, which adds sample data so every screen has something to show:

- Sports and courts, added only while there are no sports: Badminton Courts 1–3 with 4 spots each, Table Tennis Tables 1–2 with 2, and whole-court Tennis, Basketball, Football and Hockey. They are samples, not AU's courts; the shared ones keep the shared-spots screens (still in the schema, #153) visible in development.
- Programmes: BTech, BSc, BA, BBA (4 years), IMBA, IMBTech, Integrated MSc Life Sciences (5 years) and one inactive programme. These are samples; the real list is still open (#46).
- Staff: `devseed.superadmin@` and `devseed.superadmin2@` (Super admins, the second added but never signed in), `devseed.reception@` (Reception admin) and `devseed.viewonly@` (View only), all `@ahduni.edu.in`.
- Students `devseed.student01@` … `devseed.student15@`: five waiting for an ID check (one re-uploaded after a rejection), seven approved (one expiring in 20 days), one rejected, one expired and one who has not started onboarding. Their ID photos are generated grey cards saying "SAMPLE – NOT A REAL ID".
- Bookings around the current time (tomorrow's slots late in the evening), including a shared court with 3 of 4 spots taken, a full one, a no-show and cancellations, plus a week of history. Every student stays within the default limit of one booking per sport per day.
- Blocks: "WSP" on Badminton Court 3 today 16:00–17:30 and a "Team practice" series on Table 2 (Mon/Wed/Fri 08:00–09:30 for 4 weeks), with matching Activity log entries.

The `devseed.` accounts are data only: nobody can sign in as them with Google. Emails to them only ever reach Mailpit. The dev seed only adds what is missing, so it is safe on every start. It refuses to run when `APP_ENV=production`: it exits with code 2 and writes nothing. To start again from an empty database, run `docker compose down -v` (this deletes all local data, including uploaded ID photos), then `docker compose up --build` (an image built before the seed was added has no Pillow, so `migrate` would fail). To check the result:

```bash
docker compose exec db psql -U postgres -d au_sports -c 'SELECT s.name, v.name, v.capacity FROM venues v JOIN sports s ON s.id = v.sport_id ORDER BY 1, 2'
docker compose exec db psql -U postgres -d au_sports -c "SELECT email, verification_status FROM users WHERE role = 'student' ORDER BY email"
```

## Project Status

The repository contains the product, design, architecture, engineering and decision documentation, the Penpot wireframes, and the frontend in `frontend/` (every wireframe screen, running against a built-in mock backend). The Docker Compose development stack is in place; the rest of the backend and deployment are planned as GitHub milestones M0–M8 — pick issues from the milestone you are working on.

## Contributing

Follow the repository documentation for product rules, architecture constraints, API conventions, security practices, and coding standards. Before changing the implementation, keep the documentation and ADRs in sync with the resulting technical decisions.
