#!/usr/bin/env bash
# Local Antigravity CLI (`agy`) provider bridge for PEqualBQP fleet/runner.py.
# Reads the prompt from stdin and emits plain text on stdout (zero embedded secrets).
set -euo pipefail

AGY_BIN="${AGY_BIN:-$(command -v agy || true)}"
if [ -z "$AGY_BIN" ] && [ -x "${HOME}/.local/bin/agy" ]; then
  AGY_BIN="${HOME}/.local/bin/agy"
fi
if [ -z "$AGY_BIN" ]; then
  echo "ERROR: agy binary not found on PATH or ~/.local/bin/agy" >&2
  exit 127
fi

PROMPT="$(cat)"
if [ -z "$PROMPT" ]; then
  exit 0
fi

ARGS=(
  --output-format text
  --disable-slash-commands
  --effort "${AGY_EFFORT:-low}"
  --print-timeout "${AGY_TIMEOUT:-90s}"
)
if [ -n "${AGY_MODEL:-}" ]; then
  ARGS+=(--model "${AGY_MODEL}")
fi

exec "$AGY_BIN" "${ARGS[@]}" -p "$PROMPT"
