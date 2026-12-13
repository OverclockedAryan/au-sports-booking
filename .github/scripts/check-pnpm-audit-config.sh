#!/usr/bin/env bash
# Keep pnpm's non-expiring audit ignore lists out of the workspace configuration.
set -euo pipefail

file="${1:?usage: check-pnpm-audit-config.sh <pnpm-workspace.yaml>}"
if [[ ! -r "$file" ]]; then
  echo "::error file=$file::Cannot read pnpm workspace configuration" >&2
  exit 1
fi
if grep -nE "^[[:space:]]*['\"]?(audit|auditConfig)['\"]?[[:space:]]*:" "$file"; then
  echo "::error file=$file::Move audit exceptions to PNPM_AUDIT_EXCEPTIONS in .github/workflows/security.yml (they need a review date)" >&2
  exit 1
fi
