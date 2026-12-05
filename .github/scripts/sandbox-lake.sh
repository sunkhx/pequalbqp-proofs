#!/usr/bin/env bash
# Invoked only by the base checker through PEQUALBQP_REAL_LAKE on a hosted Linux runner.
set -euo pipefail
root=$PBQP_BASE
args=(--rm --pull=never --read-only --network=none --cap-drop=ALL
      --security-opt=no-new-privileges --pids-limit=256 --memory=6g --memory-swap=7g
      --tmpfs /tmp:rw,nosuid,nodev,size=256m,mode=1777
      --workdir "$root/lean" --env HOME=/tmp --env LANG=C.UTF-8
      --env "PATH=$PBQP_TC/bin:/usr/bin:/bin" --env LEAN_NUM_THREADS=2
      --env LAKE_ARTIFACT_CACHE=false --env GIT_CONFIG_COUNT=1
      --env GIT_CONFIG_KEY_0=safe.directory --env 'GIT_CONFIG_VALUE_0=*'
      --volume "$PBQP_TC:$PBQP_TC:ro" --volume "$root:$root:ro")
case "$1" in
  build)
    args+=(--user 65534:65534)
    access=rw
    ;;
  env)
    # The only `lake env` call is the kernel verifier. Give it the statement
    # snapshot created by the parent checker (0400), with no writable host mounts.
    [[ $# == 5 && $2 == "$root/lean/.lake/build/bin/checklemma" && -f $4 ]]
    args+=(--user "$(id -u):$(id -g)" --volume "$4:/tmp/statement:ro")
    set -- env "$2" "$3" /tmp/statement "$5"
    access=ro
    ;;
  *) exit 3 ;;
esac
for kind in lib/lean ir; do
  dest="$root/lean/.lake/build/$kind/PEqualBQP/Outside"
  args+=(--volume "$PBQP_OUTPUTS/$kind:$dest:$access")
done
exec docker run "${args[@]}" "$PBQP_IMAGE" "$PBQP_TC/bin/lake" "$@"
