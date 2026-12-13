#!/usr/bin/env bash
# Turns a scanner exception list into command-line flags, for .github/workflows/security.yml (#108).
#
# Usage: scan-exceptions.sh <flag> < list
#
# Each line of the list is "<ID> <review-by YYYY-MM-DD> <reason>"; blank lines and lines starting
# with "#" are skipped. For every entry whose review date is today or later (IST), and no more
# than 3 months ahead, it prints <flag> and <ID> on separate lines, ready for `mapfile`. An entry
# past its review date is dropped with a warning, so the scan fails again until someone re-checks
# it and either fixes the dependency or moves the date. Invalid dates, dates too far ahead, or a
# missing ID/date/reason are errors (exit 1).
set -euo pipefail

flag="${1:?usage: scan-exceptions.sh <flag> < list}"
today="$(TZ=Asia/Kolkata date +%F)"
latest_review_by="$(date -d "$today + 3 months" +%F)"
status=0

while read -r id review_by reason || [ -n "${id:-}" ]; do
  case "${id:-}" in
    '' | '#'*) continue ;;
  esac
  if ! [[ "$id" =~ ^[A-Za-z]+-[A-Za-z0-9-]+$ ]] \
    || ! [[ "${review_by:-}" =~ ^[0-9]{4}-[0-9]{2}-[0-9]{2}$ ]] \
    || [ "$(date -d "$review_by" +%F 2>/dev/null || true)" != "$review_by" ] \
    || [ -z "${reason:-}" ]; then
    echo "::error::Scanner exception '$id' must read '<ID> <review-by YYYY-MM-DD> <reason>'" >&2
    status=1
    continue
  fi
  if [[ "$review_by" < "$today" ]]; then
    echo "::warning::Scanner exception $id passed its review date ($review_by) and no longer applies" >&2
    continue
  fi
  if [[ "$review_by" > "$latest_review_by" ]]; then
    echo "::error::Scanner exception $id review date ($review_by) is more than 3 months ahead (latest: $latest_review_by)" >&2
    status=1
    continue
  fi
  echo "Ignoring $id until $review_by: $reason" >&2
  printf '%s\n%s\n' "$flag" "$id"
done

exit "$status"
