#!/usr/bin/env bash
# RSS memory & wall-clock watchdog for Lean kernel / checker invocations.
# Exits 137 when peak process-tree RSS exceeds PBQP_MEM_LIMIT_MB, or 124 on timeout.
set -euo pipefail

MEM_LIMIT_MB="${PBQP_MEM_LIMIT_MB:-6144}"
WALL_LIMIT_S="${PBQP_WALL_LIMIT_S:-1800}"
POLL_INTERVAL="${PBQP_MEM_POLL_S:-0.5}"

if [ "$#" -lt 1 ]; then
  echo "Usage: memory-watch.sh <command> [args...]" >&2
  exit 2
fi

case "$MEM_LIMIT_MB" in
  ''|*[!0-9]*) echo "PBQP_MEM_LIMIT_MB must be a positive integer" >&2; exit 2 ;;
esac
case "$WALL_LIMIT_S" in
  ''|*[!0-9]*) echo "PBQP_WALL_LIMIT_S must be a positive integer" >&2; exit 2 ;;
esac

tree_rss_kb() {
  local root="$1"
  ps -eo pid=,ppid=,rss= 2>/dev/null | awk -v r="$root" '
    { ppid[$1]=$2; rss[$1]=$3; pids[NR]=$1 }
    END {
      in_tree[r]=1
      changed=1
      while (changed) {
        changed=0
        for (i=1; i<=NR; i++) {
          p=pids[i]
          if (!in_tree[p] && in_tree[ppid[p]]) { in_tree[p]=1; changed=1 }
        }
      }
      total=0
      for (p in in_tree) total += rss[p]
      print total + 0
    }'
}

"$@" &
CHILD=$!
START_S="$(date +%s)"
PEAK_KB=0
LIMIT_KB=$((MEM_LIMIT_MB * 1024))
KILLED_CODE=0

while kill -0 "$CHILD" 2>/dev/null; do
  RSS_KB="$(tree_rss_kb "$CHILD" || echo 0)"
  if [ "$RSS_KB" -gt "$PEAK_KB" ]; then
    PEAK_KB="$RSS_KB"
  fi
  NOW_S="$(date +%s)"
  ELAPSED=$((NOW_S - START_S))
  if [ "$MEM_LIMIT_MB" -gt 0 ] && [ "$RSS_KB" -gt "$LIMIT_KB" ]; then
    echo "memory-watch: RSS ${RSS_KB} KiB exceeded limit ${LIMIT_KB} KiB; terminating PID ${CHILD}" >&2
    kill -TERM "$CHILD" 2>/dev/null || true
    sleep 1
    kill -KILL "$CHILD" 2>/dev/null || true
    KILLED_CODE=137
    break
  fi
  if [ "$WALL_LIMIT_S" -gt 0 ] && [ "$ELAPSED" -ge "$WALL_LIMIT_S" ]; then
    echo "memory-watch: wall clock ${ELAPSED}s exceeded limit ${WALL_LIMIT_S}s; terminating PID ${CHILD}" >&2
    kill -TERM "$CHILD" 2>/dev/null || true
    sleep 1
    kill -KILL "$CHILD" 2>/dev/null || true
    KILLED_CODE=124
    break
  fi
  sleep "$POLL_INTERVAL"
done

set +e
wait "$CHILD"
STATUS=$?
set -e

PEAK_MB=$(( (PEAK_KB + 1023) / 1024 ))
echo "memory-watch: peak_rss_mb=${PEAK_MB} exit=${STATUS}" >&2
if [ "$KILLED_CODE" -ne 0 ]; then
  exit "$KILLED_CODE"
fi
exit "$STATUS"
