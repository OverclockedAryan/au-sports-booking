# AU Sports Booking — Backend

[![backend](https://github.com/falakshah18/au-sports-booking/actions/workflows/backend.yml/badge.svg)](https://github.com/falakshah18/au-sports-booking/actions/workflows/backend.yml)

FastAPI + SQLAlchemy 2 (async, `asyncpg`) + Alembic backend for the Ahmedabad University Sports Booking system.

## Prerequisites

- Install [`uv`](https://docs.astral.sh/uv/getting-started/installation/)
- Install Python 3.13 via `uv`:

```bash
uv python install 3.13
```

## Configuration

Settings come from `app/core/config.py`: real environment variables win over `backend/.env`, which
wins over the repo-root `.env`. Copy the template once: `cp ../.env.example ../.env`. The API
refuses to start if a variable is invalid; the error names the variable, never its value.
`.env.example` points `DATABASE_URL` and `MIGRATION_DATABASE_URL` at the Compose host `db`; when
running the API outside Docker, override `DATABASE_URL` (for example in `backend/.env`) with
`localhost`. When running `alembic` or `python -m app.seed` from the host, override
`MIGRATION_DATABASE_URL` with `localhost` too: Alembic uses it whenever it is set and only falls back
to `DATABASE_URL` when it is empty (and never in production). Every variable is documented in
[docs/04-engineering/security.md](../docs/04-engineering/security.md#environment-variables).

## Common Commands

Run all commands from `backend/`:

```bash
# Install / sync dependencies from uv.lock
uv sync

# Start the development API server (routes live under /api/v1)
uv run uvicorn app.main:app --reload --port 8000 --no-access-log

# Run tests (tests marked `db` need PostgreSQL 16 at TEST_DATABASE_URL, default
# postgresql+asyncpg://postgres:postgres@localhost:5432/au_sports_test; skipped locally without it)
uv run pytest

# Skip the concurrency tests (marked `slow`), which commit real rows and truncate every table
uv run pytest -m "not slow"

# Lint & format checks
uv run ruff check .
uv run ruff format .

# Strict static type checking
uv run mypy

# Run Alembic database migrations as the owner role (MIGRATION_DATABASE_URL; outside
# production Alembic falls back to DATABASE_URL)
uv run alembic upgrade head

# Check that the models match the migrations, and that there is a single head
uv run alembic check
uv run alembic heads
```

How migrations are written and numbered: [docs/04-engineering/coding-standards.md](../docs/04-engineering/coding-standards.md#database-migrations).
How code is layered (router → service → repository, locks, error mapping): [Backend layering](../docs/04-engineering/coding-standards.md#backend-layering).

## Database Roles

In Docker Compose, migrations and the seed run in the one-shot `migrate` service as the owner role;
the API and worker connect as the least-privilege app role, which cannot change the schema
([security.md → Database roles](../docs/04-engineering/security.md#database-roles)). The image has
no entrypoint script: nothing migrates when `api` or `worker` start.

`tests/integration/test_db_privileges.py` (marker `db`) checks those privileges. It needs a database
prepared like production (roles from `deploy/postgres/init/01-roles.sh`, then `alembic upgrade head`
as the owner role) and two URLs; locally it is skipped when they are unset. Point them at the main
dev Compose database `au_sports` (port 5432 is published on `127.0.0.1`), not `au_sports_test`: that
one is for pytest as the owner role, and test fixtures recreate its schema `public`, which wipes the
grants and default privileges there.

```bash
TEST_OWNER_DATABASE_URL=postgresql+asyncpg://au_sports_owner:<DB_OWNER_PASSWORD>@localhost:5432/au_sports \
TEST_APP_DATABASE_URL=postgresql+asyncpg://au_sports_app:<DB_APP_PASSWORD>@localhost:5432/au_sports \
uv run pytest tests/integration/test_db_privileges.py
```

## Worker & Seed Entrypoints

```bash
uv run python -m app.worker

# Idempotent seed, as the owner role (same URL rule as Alembic): the settings row only. No sports
# or courts (a Super admin adds them, #152), programmes or users.
uv run python -m app.seed

# Plus sample sports and courts (while there are no sports), programmes, devseed.* staff and
# students, placeholder ID photos (written under ID_CARD_STORAGE_DIR: set an absolute local folder
# when running from the host), bookings, blocks and audit rows. Exits with code 2, writing
# nothing, when APP_ENV=production.
uv run python -m app.seed --dev
```

What each seed creates: [database.md → Seed Data](../docs/03-architecture/database.md#seed-data)
and the root README's "Sample data" section. The seed's database tests
(`tests/integration/test_seed.py`) run in rolled-back transactions with a temporary photo folder;
the one that runs `python -m app.seed` itself commits, then empties every table again.
