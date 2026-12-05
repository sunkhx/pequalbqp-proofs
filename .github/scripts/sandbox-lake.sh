#!/usr/bin/env bash
# Invoked only by the base checker through PEQUALBQP_REAL_LAKE on a hosted Linux runner.
set -euo pipefail
root=$PBQP_BASE
args=(--pull=never --read-only --network=none --cap-drop=ALL
      --security-opt=no-new-privileges --pids-limit=256
      --tmpfs /tmp:rw,nosuid,nodev,size=256m,mode=1777
      --workdir "$root/lean" --env HOME=/tmp --env LANG=C.UTF-8
      --env "PATH=$PBQP_TC/bin:/usr/bin:/bin" --env LEAN_NUM_THREADS=2
      --env LAKE_ARTIFACT_CACHE=false --env GIT_CONFIG_COUNT=1
      --env GIT_CONFIG_KEY_0=safe.directory --env 'GIT_CONFIG_VALUE_0=*'
      --volume "$PBQP_TC:$PBQP_TC:ro" --volume "$root:$root:ro")
case "$1" in
  build)
    args+=(--rm --user 65534:65534 --memory=6g --memory-swap=7g)
    access=rw
    ;;
  env)
    # The only `lake env` call is the kernel verifier. Give it the statement
    # snapshot created by the parent checker (0400), with no writable host mounts.
    [[ $# == 5 && $2 == "$root/lean/.lake/build/bin/checklemma" && -f $4 ]]
    # Replay holds several kernel environments at once. Keep 3 GiB for the
    # host; the untrusted compile above retains its independent, lower limit.
    total=$(awk '/^MemTotal:/ {print int($2/1024)}' /proc/meminfo)
    ram=$((total - 3072))
    (( ram >= 4096 )) || { echo 'insufficient runner RAM for kernel replay' >&2; exit 3; }
    # Docker's --memory-swap includes RAM. Never request more than host swap.
    swap=$(awk '/^SwapTotal:/ {print int($2/1024)}' /proc/meminfo)
    (( swap <= 8192 )) || swap=8192
    receipt=$(mktemp -d)
    cleanup() {
      if [[ -s $receipt/id ]]; then
        docker inspect --format='kernel container: exit={{.State.ExitCode}} OOMKilled={{.State.OOMKilled}}' "$(<"$receipt/id")" >&2 || true
        docker rm -f "$(<"$receipt/id")" >/dev/null || true
      fi
      rm -f "$receipt/id"; rmdir "$receipt"
    }
    trap cleanup EXIT
    args+=(--cidfile "$receipt/id" --memory="${ram}m" --memory-swap="$((ram+swap))m"
           --user "$(id -u):$(id -g)" --volume "$4:/tmp/statement:ro")
    printf 'kernel replay budget: %s MiB RAM + %s MiB swap\n' "$ram" "$swap" >&2
    set -- env "$2" "$3" /tmp/statement "$5"
    access=ro
    ;;
  *) exit 3 ;;
esac
for kind in lib/lean ir; do
  dest="$root/lean/.lake/build/$kind/PEqualBQP/Outside"
  args+=(--volume "$PBQP_OUTPUTS/$kind:$dest:$access")
done
docker run "${args[@]}" "$PBQP_IMAGE" "$PBQP_TC/bin/lake" "$@"
