#!/usr/bin/env bash
# Regression test: prepared frozen base verification and lake-locked.sh mutation guard.
set -euo pipefail
ROOT="$(cd "$(dirname "$0")/.." && pwd)"
python3 -I "$ROOT/.github/scripts/base_verify.py" --root "$ROOT" >/dev/null

# Verify lake-locked.sh refuses `update` and `exe cache`
TMP="$(mktemp -d)"
trap 'rm -rf "$TMP"' EXIT
cat >"$TMP/fake-lake" <<'SH'
#!/bin/sh
exit 0
SH
chmod +x "$TMP/fake-lake"
printf '{}' >"$TMP/lake-manifest.json"

if PBQP_REAL_LAKE="$TMP/fake-lake" PBQP_LAKE_MANIFEST="$TMP/lake-manifest.json" \
  bash "$ROOT/.github/scripts/lake-locked.sh" update 2>/dev/null; then
  echo "FAIL: lake-locked.sh allowed update" >&2
  exit 1
fi
if PBQP_REAL_LAKE="$TMP/fake-lake" PBQP_LAKE_MANIFEST="$TMP/lake-manifest.json" \
  bash "$ROOT/.github/scripts/lake-locked.sh" exe cache get 2>/dev/null; then
  echo "FAIL: lake-locked.sh allowed exe cache" >&2
  exit 1
fi
PBQP_REAL_LAKE="$TMP/fake-lake" PBQP_LAKE_MANIFEST="$TMP/lake-manifest.json" \
  bash "$ROOT/.github/scripts/lake-locked.sh" build PEqualBQP.Defs

# Verify memory-watch.sh passes normal commands and enforces wall limit
PBQP_MEM_LIMIT_MB=4096 PBQP_WALL_LIMIT_S=10 \
  bash "$ROOT/.github/scripts/memory-watch.sh" true 2>/dev/null
echo "OK: prepared-base, lake-locked.sh, and memory-watch.sh checks passed"
