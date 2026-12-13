#!/usr/bin/env bash
# Validate expiry and review requirements for the Trivy exception file.
set -euo pipefail

file="${1:?usage: validate-trivyignore.sh <file>}"
today="$(TZ=Asia/Kolkata date +%F)"
latest_expiry="$(date -d "$today + 3 months" +%F)"
status=0
comment=""
declare -A seen=()

while IFS= read -r line || [[ -n "$line" ]]; do
  line="${line%$'\r'}"
  if [[ "$line" =~ ^[[:space:]]*$ ]]; then
    comment=""
    continue
  fi
  if [[ "$line" =~ ^[[:space:]]*#(.*)$ ]]; then
    detail="${BASH_REMATCH[1]//[[:space:]]/}"
    if [[ -n "$detail" ]]; then
      comment+="$detail"
    fi
    continue
  fi

  if [[ ! "$line" =~ ^[[:space:]]*([[:alnum:]][[:alnum:].:_-]*)[[:space:]]+exp:([0-9]{4}-[0-9]{2}-[0-9]{2})[[:space:]]*$ ]]; then
    echo "::error file=$file::Invalid Trivy exception; expected '<ID> exp:YYYY-MM-DD': $line" >&2
    status=1
    comment=""
    continue
  fi

  id="${BASH_REMATCH[1]}"
  expiry="${BASH_REMATCH[2]}"
  if [[ -z "$comment" ]]; then
    echo "::error file=$file::Trivy exception $id needs a non-empty reason comment directly above it" >&2
    status=1
  fi
  comment=""

  if [[ -n "${seen[$id]+x}" ]]; then
    echo "::error file=$file::Duplicate Trivy exception for $id" >&2
    status=1
  fi
  seen[$id]=1

  if [[ "$(date -d "$expiry" +%F 2>/dev/null || true)" != "$expiry" ]]; then
    echo "::error file=$file::Trivy exception $id has an invalid expiry date: $expiry" >&2
    status=1
    continue
  fi
  if [[ "$expiry" < "$today" ]]; then
    echo "::error file=$file::Trivy exception $id expired on $expiry" >&2
    status=1
  elif [[ "$expiry" > "$latest_expiry" ]]; then
    echo "::error file=$file::Trivy exception $id expires more than 3 months ahead (latest: $latest_expiry)" >&2
    status=1
  fi
done < "$file"

exit "$status"
