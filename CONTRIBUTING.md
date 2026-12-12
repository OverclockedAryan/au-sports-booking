# Contributing

Thanks for helping build the AU Sports Booking system. Read
[`docs/04-engineering/coding-standards.md`](docs/04-engineering/coding-standards.md) and
[`docs/04-engineering/security.md`](docs/04-engineering/security.md) first.

## One-time setup

Nothing is installed globally. Install [uv](https://docs.astral.sh/uv/) and
[pnpm](https://pnpm.io/), then from the repo root:

```bash
uvx pre-commit install
```

This runs formatting, secret and large-file checks (including gitleaks and private-key
detection) on every commit. Run them on the whole repo with
`uvx pre-commit run --all-files`. Never bypass the hooks with `--no-verify`.

## Picking an issue

- Work through milestones in order (M0 first).
- Check the **Dependencies** section of the issue; do not start an issue whose
  dependencies have not merged.
- Comment on the issue to claim it. Look for `good first issue` if you are new.

## Branches, commits and PRs

- Branch names: `feat/<issue-number>-<slug>`, `fix/<issue-number>-<slug>`,
  `docs/<issue-number>-<slug>`, `chore/<issue-number>-<slug>`.
- [Conventional Commits](https://www.conventionalcommits.org/), for example
  `feat(booking): add slot hold endpoint (#42)`.
- One issue per PR, with `Closes #<issue>` in the description. Update docs and ADRs in the
  same PR as the code.
- Aim for PRs under about 400 changed lines. Split larger work into slices.
- PRs are squash-merged.

## Running checks locally

Backend (from `backend/`):

```bash
uv run ruff check .
uv run ruff format --check .
uv run mypy
uv run pytest
```

Frontend (from `frontend/`):

```bash
pnpm install --frozen-lockfile
pnpm lint
pnpm typecheck
pnpm test
pnpm build
```

## Branch protection proposal (for the repo owner)

Contributors cannot change repository settings, so this is a proposal for the repo owner to
apply. It creates a ruleset on `main` that requires:

- a pull request, with 1 approving review and Code Owner review
- stale approvals dismissed on new pushes
- all conversations resolved
- status checks `lint`, `test`, `docker-build` (from the backend CI workflow, #5),
  `Lint, typecheck, test, build` (the job in `.github/workflows/frontend.yml`) and
  `python-deps`, `frontend-deps`, `secrets`, `images (api)`, `images (nginx)`, `actionlint`
  (from `.github/workflows/security.yml`, #108), with branches up to date before merging
- no force pushes, no deletions, linear history (squash merge only)

Run as a repo admin, after the backend CI and security workflows have run at least once so the
check names exist:

```bash
gh api --method POST repos/falakshah18/au-sports-booking/rulesets --input - <<'JSON'
{
  "name": "main protection",
  "target": "branch",
  "enforcement": "active",
  "conditions": { "ref_name": { "include": ["~DEFAULT_BRANCH"], "exclude": [] } },
  "rules": [
    { "type": "deletion" },
    { "type": "non_fast_forward" },
    { "type": "required_linear_history" },
    {
      "type": "pull_request",
      "parameters": {
        "required_approving_review_count": 1,
        "dismiss_stale_reviews_on_push": true,
        "require_code_owner_review": true,
        "require_last_push_approval": false,
        "required_review_thread_resolution": true,
        "allowed_merge_methods": ["squash"]
      }
    },
    {
      "type": "required_status_checks",
      "parameters": {
        "strict_required_status_checks_policy": true,
        "required_status_checks": [
          { "context": "lint" },
          { "context": "test" },
          { "context": "docker-build" },
          { "context": "Lint, typecheck, test, build" },
          { "context": "python-deps" },
          { "context": "frontend-deps" },
          { "context": "secrets" },
          { "context": "images (api)" },
          { "context": "images (nginx)" },
          { "context": "actionlint" }
        ]
      }
    }
  ]
}
JSON
```

Click path instead: Settings > Rules > Rulesets > New branch ruleset, target the default
branch, and tick the options listed above.

Caveats:

- `frontend.yml` only runs when `frontend/**` changes. A required check that never runs blocks
  the PR, so either remove the `paths` filter from the frontend workflow or drop that check
  from the ruleset until it does. Check the backend workflow for the same issue.
  `security.yml` has no `paths` filter, so its checks run on every PR.
- A required check's `context` is the job's check-run name: the job name without the
  `workflow / ` prefix and `(pull_request)` suffix the PR's checks list shows (`lint`, not
  `backend / lint`). Compare with a recent PR before saving.
- `trivy-config (warn only)` in `security.yml` never fails, so it is not a required check.
- Code Owner review only works once `.github/CODEOWNERS` contains real usernames or teams.
- Settings for Dependabot, secret scanning, push protection, CodeQL and private vulnerability
  reporting: [docs/07-operations/security-scanning.md](docs/07-operations/security-scanning.md#repository-settings-repo-owner).
