#!/usr/bin/env bash
# Shared ephemeral hosted-runner setup for proof PRs and merged compositions.
set -euo pipefail
export PBQP_IMAGE=docker.io/library/buildpack-deps@sha256:340c09446966c07cc44318a4f8666e7724a20df69dc3957ae43fa14ac5aef9f0
if [[ $1 == install ]]; then
  sudo rm -rf /usr/local/lib/android /usr/share/dotnet
  sh .github/scripts/install-elan.sh v4.4.0 0e8250aa2be86c7af929ade68db617af9edc8b9ccf6eaf5ece228250d0d032e2 \
    "$HOME/.elan" "$(<lean/lean-toolchain)"
  echo "$HOME/.elan/bin" >> "$GITHUB_PATH"
  docker pull "$PBQP_IMAGE"
  exit
fi
trap 'exit 3' ERR
[[ $1 == judge ]]
tc=$(cd lean && elan which lean)
outputs="$RUNNER_TEMP/lean-outputs"
mkdir "$outputs"
sudo mount -t tmpfs -o size=512m,nosuid,nodev tmpfs "$outputs"
chmod -R a+rX lean/.lake
for kind in lib/lean ir; do
  mkdir -p "lean/.lake/build/$kind/PEqualBQP/Outside"
  sudo install -d -m 755 -o 65534 -g 65534 "$outputs/$kind"
done
export PBQP_BASE="$PWD" PBQP_TC="$(dirname "$(dirname "$tc")")" PBQP_OUTPUTS="$outputs"
# Fail before intake on an unreadable cache or bad mount. Preserve the judge's refusal/fault distinction.
.github/scripts/sandbox-lake.sh build --no-build +PEqualBQP.Defs || exit 3
budget=1800
if [[ -f $RUNNER_TEMP/intake/origin-statement ]]; then budget=3600; fi
exec env -i HOME="$HOME" PATH="$PATH" LANG=C.UTF-8 PBQP_BASE="$PBQP_BASE" PBQP_TC="$PBQP_TC" \
  PBQP_IMAGE="$PBQP_IMAGE" PBQP_OUTPUTS="$outputs" PEQUALBQP_REAL_LAKE="$PWD/.github/scripts/sandbox-lake.sh" \
  timeout --kill-after=30 "$budget" python3 -I .github/scripts/proof_pr.py judge "$RUNNER_TEMP/intake"
