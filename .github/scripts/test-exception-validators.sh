#!/usr/bin/env bash
# Regression tests for the scan-exception validators used by security.yml.
set -euo pipefail

script_dir="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
tmp="$(mktemp -d)"
trap 'rm -rf "$tmp"' EXIT

today="$(TZ=Asia/Kolkata date +%F)"
latest="$(date -d "$today + 3 months" +%F)"
yesterday="$(date -d "$today - 1 day" +%F)"
too_far="$(date -d "$today + 4 months" +%F)"
today_utc="$(date -u +%F)"
latest_trivy="$(date -u -d "$today_utc + 3 months" +%F)"
yesterday_utc="$(date -u -d "$today_utc - 1 day" +%F)"
too_far_trivy="$(date -u -d "$today_utc + 4 months" +%F)"

fail() {
  echo "FAIL: $*" >&2
  exit 1
}

expect_scan_success() {
  input="$1"
  expected="$2"
  printf '%s\n' "$input" > "$tmp/scan-exceptions"
  if ! bash "$script_dir/scan-exceptions.sh" --ignore-vuln \
    < "$tmp/scan-exceptions" > "$tmp/output" 2> "$tmp/error"; then
    cat "$tmp/error" >&2
    fail "valid dependency exceptions were rejected"
  fi
  actual="$(cat "$tmp/output")"
  [[ "$actual" == "$expected" ]] || fail "unexpected dependency exception flags: $actual"
}

expect_scan_failure() {
  input="$1"
  printf '%s\n' "$input" > "$tmp/scan-exceptions"
  if bash "$script_dir/scan-exceptions.sh" --ignore-vuln \
    < "$tmp/scan-exceptions" > "$tmp/output" 2> "$tmp/error"; then
    fail "invalid dependency exception was accepted: $input"
  fi
}

expect_trivy_success() {
  printf '%s\n' "$1" > "$tmp/trivyignore"
  bash "$script_dir/validate-trivyignore.sh" "$tmp/trivyignore" \
    || fail "valid Trivy exceptions were rejected"
}

expect_trivy_crlf_success() {
  printf '# Windows line endings are accepted\r\nCVE-2026-12345 exp:%s\r\n' "$latest_trivy" \
    > "$tmp/trivyignore"
  bash "$script_dir/validate-trivyignore.sh" "$tmp/trivyignore" \
    || fail "valid CRLF Trivy exception was rejected"
}

expect_trivy_failure() {
  printf '%s\n' "$1" > "$tmp/trivyignore"
  if bash "$script_dir/validate-trivyignore.sh" "$tmp/trivyignore" \
    > "$tmp/output" 2> "$tmp/error"; then
    fail "invalid Trivy exception was accepted: $1"
  fi
}

expect_pnpm_rejection() {
  printf '%s\n' "$1" > "$tmp/pnpm-workspace.yaml"
  if bash "$script_dir/check-pnpm-audit-config.sh" "$tmp/pnpm-workspace.yaml" \
    > "$tmp/output" 2> "$tmp/error"; then
    fail "pnpm audit ignore configuration was accepted: $1"
  fi
}

# Dependency exceptions: valid IDs, multiple entries, the exact date boundary, and expired entries.
expect_scan_success "# scanner exceptions
GHSA-aaaa-bbbb-cccc $latest reviewed reason
CVE-2026-12345 $today another reviewed reason" \
  "--ignore-vuln
GHSA-aaaa-bbbb-cccc
--ignore-vuln
CVE-2026-12345"
expect_scan_success "GHSA-aaaa-bbbb-cccc $yesterday old exception" ""
grep -q 'passed its review date' "$tmp/error" || fail "expired dependency exception did not warn"
expect_scan_failure "GHSA-aaaa-bbbb-cccc $too_far review date exceeds policy"
expect_scan_failure "GHSA-aaaa-bbbb-cccc 2027-02-31 invalid calendar date"
expect_scan_failure "GHSA-aaaa-bbbb-cccc $today"
expect_scan_failure "GHSA- $today invalid ID"
expect_scan_failure "GHSA-aaaa-bbbb-cccc $today valid
GHSA-bbbb-cccc-dddd $too_far invalid mixed list"

# Image exceptions: comments, CRLF, expiry boundaries, syntax, and duplicate IDs.
expect_trivy_success "# image reason checked by devops
CVE-2026-12345 exp:$latest_trivy"
expect_trivy_crlf_success
expect_trivy_success "# comments only
# are safe without active exceptions"
expect_trivy_failure "# image reason
CVE-2026-12345 exp:$today_utc"
expect_trivy_failure "# image reason
CVE-2026-12345 exp:$yesterday_utc"
expect_trivy_failure "# image reason
CVE-2026-12345 exp:$too_far_trivy"
expect_trivy_failure "# image reason
CVE-2026-12345 exp:2027-02-31"
printf '%s\n%s\n' '#   ' "CVE-2026-12345 exp:$latest_trivy" > "$tmp/trivyignore"
if bash "$script_dir/validate-trivyignore.sh" "$tmp/trivyignore" \
  > "$tmp/output" 2> "$tmp/error"; then
  fail "whitespace-only Trivy reason was accepted"
fi
expect_trivy_failure "CVE-2026-12345 exp:$latest_trivy"
expect_trivy_failure "# image reason
CVE-2026-12345"
expect_trivy_failure "# first reason
CVE-2026-12345 exp:$latest_trivy
# duplicate reason
CVE-2026-12345 exp:$latest_trivy"

# pnpm's permanent audit ignore configuration must stay out of workspace YAML.
for key in 'audit:' '  audit:' 'audit :' "'audit':" '"auditConfig" :'; do
  expect_pnpm_rejection "$key"
done
printf '%s\n' '# audit:' 'auditLevel: high' 'packages: {}' > "$tmp/pnpm-workspace.yaml"
bash "$script_dir/check-pnpm-audit-config.sh" "$tmp/pnpm-workspace.yaml" \
  || fail "safe pnpm workspace configuration was rejected"
if bash "$script_dir/check-pnpm-audit-config.sh" "$tmp/missing.yaml" >/dev/null 2>&1; then
  fail "missing pnpm workspace file was accepted"
fi

echo "All scanner exception validator tests passed."
