#!/usr/bin/env bash
# Unprivileged Linux network + PID namespace wrapper (defense-in-depth alongside Docker).
# Refuses execution without unshare unless PBQP_ALLOW_NO_UNSHARE=1 is explicitly set for local tests.
set -euo pipefail

if [ "$#" -lt 1 ]; then
  echo "Usage: locked-ns.sh <command> [args...]" >&2
  exit 2
fi

if command -v unshare >/dev/null 2>&1 && [ "$(uname -s)" = "Linux" ]; then
  exec unshare --user --map-root-user --net --pid --fork --mount-proc -- "$@"
fi

if [ "${PBQP_ALLOW_NO_UNSHARE:-0}" = "1" ]; then
  exec "$@"
fi

echo "REFUSED: Linux unshare namespace isolation unavailable (set PBQP_ALLOW_NO_UNSHARE=1 only for offline tests)" >&2
exit 3
