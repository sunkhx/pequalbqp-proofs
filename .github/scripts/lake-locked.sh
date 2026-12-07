#!/usr/bin/env bash
# Locked `lake` wrapper: blocks dependency/network mutations and verifies lake-manifest.json
# remains byte-identical before and after invocation.
set -euo pipefail

REAL_LAKE="${PBQP_REAL_LAKE:-$(command -v lake || true)}"
MANIFEST="${PBQP_LAKE_MANIFEST:-lake-manifest.json}"

if [ -z "$REAL_LAKE" ]; then
  echo "REFUSED: lake binary not found" >&2
  exit 3
fi

sub="${1:-}"
case "$sub" in
  update|new|init|upload|script)
    echo "REFUSED: lake '$sub' is blocked by lake-locked.sh" >&2
    exit 3
    ;;
  exe)
    if [ "${2:-}" = "cache" ]; then
      echo "REFUSED: 'lake exe cache' is blocked during locked offline checking" >&2
      exit 3
    fi
    ;;
esac

hash_file() {
  if [ -f "$1" ]; then
    python3 -c 'import hashlib, pathlib, sys; print(hashlib.sha256(pathlib.Path(sys.argv[1]).read_bytes()).hexdigest())' "$1"
  else
    echo "MISSING"
  fi
}

BEFORE="$(hash_file "$MANIFEST")"
export LAKE_ARTIFACT_CACHE=false
export LAKE_NO_CACHE=1
"$REAL_LAKE" "$@"
AFTER="$(hash_file "$MANIFEST")"

if [ "$BEFORE" != "$AFTER" ]; then
  echo "REFUSED: ${MANIFEST} changed during locked lake invocation (${BEFORE} -> ${AFTER})" >&2
  exit 3
fi
