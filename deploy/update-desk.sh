#!/usr/bin/env bash
# Zero-downtime operator rollout helper for the hosted PEqualBQP Proof Desk
# (matches onemorebench/deploy/PROOF_DESK.md: immutable read-only checkout +
# online SQLite backup before restart; never runs `init` or prints secrets).
set -euo pipefail

usage() {
  cat <<'USAGE'
Usage: deploy/update-desk.sh <COMMIT_SHA> [--deploy-dir DIR] [--proofs-root DIR] [--backup-dir DIR] [--compose-file FILE]... [--dry-run]

Arguments:
  COMMIT_SHA          Full 40-char lowercase Git commit SHA of xi-zhao/pequalbqp-proofs to deploy.

Options:
  --deploy-dir DIR    OneMoreBench deploy/ directory containing docker-compose.yml, .env, .proof-desk.env
                      (default: $OMB_DEPLOY_DIR or /srv/onemorebench/deploy)
  --proofs-root DIR   Parent directory holding immutable checkouts /srv/pequalbqp/proofs-<short>
                      (default: /srv/pequalbqp)
  --backup-dir DIR    Host directory to copy pre-upgrade SQLite online backup into
                      (default: /srv/pequalbqp/backups)
  --compose-file FILE Extra docker compose overlay file relative to --deploy-dir (repeatable;
                      compose.static-preview.yml and compose.fleet-key.yml are included automatically when present)
  --repo-url URL      Read-only proofs repo URL (default: https://github.com/xi-zhao/pequalbqp-proofs.git)
  --desk-url URL      Public Desk URL to verify after restart (default: https://desk.onemorebench.com)
  --dry-run           Print planned steps without modifying files or restarting containers
USAGE
}

COMMIT="${1:-}"
if [ -z "$COMMIT" ] || [ "$COMMIT" = "-h" ] || [ "$COMMIT" = "--help" ]; then
  usage
  exit 1
fi
shift

if ! printf '%s' "$COMMIT" | grep -Eq '^[0-9a-f]{40}$'; then
  echo "ERROR: COMMIT_SHA must be a full 40-character lowercase hex SHA." >&2
  exit 1
fi

DEPLOY_DIR="${OMB_DEPLOY_DIR:-/srv/onemorebench/deploy}"
PROOFS_ROOT="/srv/pequalbqp"
BACKUP_DIR="/srv/pequalbqp/backups"
REPO_URL="https://github.com/xi-zhao/pequalbqp-proofs.git"
DESK_URL="https://desk.onemorebench.com"
EXTRA_COMPOSE=()
DRY_RUN=0

while [ "$#" -gt 0 ]; do
  case "$1" in
    --deploy-dir) DEPLOY_DIR="$2"; shift 2 ;;
    --proofs-root) PROOFS_ROOT="$2"; shift 2 ;;
    --backup-dir) BACKUP_DIR="$2"; shift 2 ;;
    --compose-file) EXTRA_COMPOSE+=("$2"); shift 2 ;;
    --repo-url) REPO_URL="$2"; shift 2 ;;
    --desk-url) DESK_URL="$2"; shift 2 ;;
    --dry-run) DRY_RUN=1; shift ;;
    *) echo "Unknown option: $1" >&2; usage >&2; exit 1 ;;
  esac
done

SHORT="${COMMIT:0:7}"
TARGET_DIR="${PROOFS_ROOT}/proofs-${SHORT}"
STAMP="$(date -u +%Y%m%dT%H%M%SZ)"
RUN_ID="$(python3 -c 'import secrets; print(secrets.token_hex(4))')"
BACKUP_NAME="pre-upgrade-${SHORT}-${STAMP}-${RUN_ID}.sqlite"

run() {
  if [ "$DRY_RUN" -eq 1 ]; then
    printf '[dry-run] %s\n' "$*"
  else
    "$@"
  fi
}

wrapper_revision() {
  python3 - "$1" <<'PY'
import ast
import pathlib
import re
import sys

tree = ast.parse(pathlib.Path(sys.argv[1]).read_bytes())
pins = [node.value.value for node in tree.body if isinstance(node, ast.Assign)
        and any(isinstance(t, ast.Name) and t.id == 'REVISION' for t in node.targets)
        and isinstance(node.value, ast.Constant)]
if len(pins) != 1 or not isinstance(pins[0], str) or not re.fullmatch('[0-9a-f]{40}', pins[0]):
    sys.exit('ERROR: expected exactly one literal REVISION pin in the host wrapper')
print(pins[0])
PY
}

WRAPPER="${DEPLOY_DIR}/proof_desk_service.py"
if [ -e "$WRAPPER" ] && [ "$(wrapper_revision "$WRAPPER")" != "$COMMIT" ]; then
  echo "ERROR: host wrapper REVISION differs from requested checkout; stage the matching wrapper first." >&2
  exit 1
fi

echo "==> Step 1: Prepare immutable checkout ${TARGET_DIR} (${COMMIT})"
if [ -d "$TARGET_DIR/.git" ]; then
  EXISTING="$(git -C "$TARGET_DIR" rev-parse HEAD 2>/dev/null || true)"
  if [ "$EXISTING" != "$COMMIT" ]; then
    echo "ERROR: ${TARGET_DIR} already exists at ${EXISTING:-unknown}, expected ${COMMIT}." >&2
    exit 1
  fi
  echo "    Already checked out at ${COMMIT}."
else
  run git init "$TARGET_DIR"
  run git -C "$TARGET_DIR" fetch --depth=1 "$REPO_URL" "$COMMIT"
  run git -C "$TARGET_DIR" checkout --detach FETCH_HEAD
  run chmod -R a-w "$TARGET_DIR" 2>/dev/null || true
fi

rc() {
  (
    cd "$DEPLOY_DIR"
    local files=(-f docker-compose.yml)
    if [ "${#EXTRA_COMPOSE[@]}" -gt 0 ]; then
      files+=(-f compose.proof-desk.yml)
      for cf in "${EXTRA_COMPOSE[@]}"; do
        files+=(-f "$cf")
      done
    else
      if [ -f compose.static-preview.yml ]; then
        files+=(-f compose.static-preview.yml)
      fi
      files+=(-f compose.proof-desk.yml)
      if [ -f compose.fleet-key.yml ]; then
        files+=(-f compose.fleet-key.yml)
      fi
    fi
    docker compose --env-file .env --env-file .proof-desk.env \
      "${files[@]}" "$@"
  )
}

# Snapshot the active wrapper as well as the env file. The next container binds
# the staged host wrapper, whose revision pin can differ from the running one.
ENV_FILE="${DEPLOY_DIR}/.proof-desk.env"
rollback_dir=''
restore_needed=0
finish_rollout() {
  local result=$?
  trap - EXIT
  if [[ "$restore_needed" == 1 ]]; then
    echo "Restoring previous Proof Desk configuration." >&2
    if mv -f "$rollback_dir/previous.env" "$ENV_FILE" &&
       { [[ ! -f "$rollback_dir/previous.py" ]] || mv -f "$rollback_dir/previous.py" "$WRAPPER"; } &&
       rc config --quiet && rc up -d --no-deps --no-build --wait proof-desk &&
       curl -fsS --max-time 20 -o /dev/null http://127.0.0.1:8099/desk/stats; then
      echo "Previous Proof Desk restored and /desk/stats verified." >&2
    else
      echo "ERROR: rollback verification failed; inspect proof-desk and $rollback_dir." >&2
      exit 1
    fi
    result=1
  fi
  if [[ -n "$rollback_dir" ]]; then rm -rf -- "$rollback_dir"; fi
  exit "$result"
}

if [[ "$DRY_RUN" == 0 ]]; then
  [[ -f "$ENV_FILE" ]] || { echo "ERROR: Missing $ENV_FILE" >&2; exit 1; }
  rollback_dir=$(mktemp -d "$DEPLOY_DIR/.proof-desk-rollout.XXXXXXXX")
  trap finish_rollout EXIT
  trap 'exit 130' INT
  trap 'exit 143' TERM
  cp -p "$ENV_FILE" "$rollback_dir/previous.env"
  cid=$(rc ps -q proof-desk || true)
  if [[ -n "$cid" ]]; then
    docker inspect --format '{{json .Mounts}}' "$cid" > "$rollback_dir/mounts.json"
  fi
  if [[ -f "$WRAPPER" ]]; then
    cp -p "$WRAPPER" "$rollback_dir/previous.py"
    [[ -s "$rollback_dir/mounts.json" ]] || { echo "ERROR: cannot inspect running proof-desk container" >&2; exit 1; }
    wrapper_dest=$(python3 - "$rollback_dir/mounts.json" "$WRAPPER" <<'PY'
import json
import os
import sys

mounts = json.load(open(sys.argv[1], encoding="utf-8"))
paths = [m["Destination"] for m in mounts if os.path.realpath(m["Source"]) == os.path.realpath(sys.argv[2])]
if len(paths) != 1:
    sys.exit("ERROR: cannot locate the active Proof Desk wrapper mount")
print(paths[0])
PY
)
    rc exec -T proof-desk cat "$wrapper_dest" > "$rollback_dir/previous.py"
    live_revision=$(python3 - "$rollback_dir/mounts.json" "$PROOFS_ROOT" <<'PY'
import json
from pathlib import Path
import subprocess
import sys

mounts = json.loads(Path(sys.argv[1]).read_bytes())
root = Path(sys.argv[2]).resolve()
paths = [Path(m["Source"]).resolve() for m in mounts]
checkouts = [p for p in paths if p.parent == root and (p / ".git").exists()]
if len(checkouts) != 1:
    sys.exit("ERROR: cannot identify the running immutable checkout under --proofs-root")
print(subprocess.check_output(["git", "-C", checkouts[0], "rev-parse", "HEAD"], text=True).strip())
PY
)
    if [[ "$(wrapper_revision "$rollback_dir/previous.py")" != "$live_revision" ]]; then
      echo 'ERROR: no matching rollback wrapper in the running container; stage wrapper updates by atomic rename.' >&2
      exit 1
    fi
  fi
  state_source=$(python3 - "$rollback_dir/mounts.json" "$ENV_FILE" "$PROOFS_ROOT" <<'PY'
import json
from pathlib import Path
import re
import sys

mounts_file = Path(sys.argv[1])
if mounts_file.is_file() and mounts_file.stat().st_size > 0:
    mounts = json.loads(mounts_file.read_bytes())
    sources = [m["Source"] for m in mounts if m.get("Destination") == "/var/lib/pequalbqp" and m.get("Source")]
    if len(sources) == 1:
        print(sources[0])
        sys.exit(0)
env_file = Path(sys.argv[2])
if env_file.is_file():
    for line in env_file.read_text(encoding="utf-8").splitlines():
        m = re.match(r"^PBQP_STATE_DIR=(.+)$", line.strip())
        if m:
            val = m.group(1).strip().strip('"').strip("'")
            if val:
                print(val)
                sys.exit(0)
print(str(Path(sys.argv[3]) / "state"))
PY
)
fi

echo "==> Step 2: Online SQLite backup (never run init on an existing season!)"
run mkdir -p "$BACKUP_DIR"
if [ "$DRY_RUN" -eq 1 ]; then
  echo "[dry-run] rc run --rm --no-deps -T proof-desk backup /var/lib/pequalbqp/${BACKUP_NAME}"
else
  if [[ -f "$WRAPPER" ]]; then
    rc exec -T proof-desk python3 "$wrapper_dest" backup "/var/lib/pequalbqp/${BACKUP_NAME}"
  else
    rc run --rm --no-deps -T proof-desk backup "/var/lib/pequalbqp/${BACKUP_NAME}"
  fi
  src_backup="${state_source}/${BACKUP_NAME}"
  dst_backup="${BACKUP_DIR}/${BACKUP_NAME}"
  if [ "$(python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$src_backup")" != "$(python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "$dst_backup")" ]; then
    if [ -e "$dst_backup" ]; then
      echo "ERROR: backup destination ${dst_backup} already exists; refusing to accept stale data." >&2
      exit 1
    fi
    if [ ! -s "$src_backup" ]; then
      echo "ERROR: expected SQLite backup at ${src_backup} (from /var/lib/pequalbqp mount) was not created." >&2
      exit 1
    fi
    mv -n "$src_backup" "$dst_backup"
    if [ -e "$src_backup" ]; then
      echo "ERROR: failed to move fresh SQLite backup from ${src_backup} to ${dst_backup} (destination collision)." >&2
      exit 1
    fi
  fi
  if [ ! -s "$dst_backup" ]; then
    echo "ERROR: verified SQLite backup missing or empty at ${dst_backup}." >&2
    exit 1
  fi
  chmod 0600 "$dst_backup"
  echo "    Backup saved to ${dst_backup}"
fi

echo "==> Step 3: Validate Compose config (never printing expanded secrets)"
if [ "$DRY_RUN" -eq 1 ]; then
  echo "[dry-run] Update PBQP_CHECKOUT=${TARGET_DIR} in ${DEPLOY_DIR}/.proof-desk.env"
  echo "[dry-run] rc config --quiet"
  echo "[dry-run] rc up -d --no-deps --no-build --wait proof-desk"
else
  cp -p "$ENV_FILE" "$rollback_dir/next.env"
  python3 - "$rollback_dir/next.env" "$TARGET_DIR" <<'PY'
import pathlib, re, sys
p = pathlib.Path(sys.argv[1])
target = sys.argv[2]
lines = p.read_text(encoding="utf-8").splitlines()
replaced = False
out = []
for line in lines:
    if re.match(r"^PBQP_CHECKOUT=", line):
        out.append(f"PBQP_CHECKOUT={target}")
        replaced = True
    else:
        out.append(line)
if not replaced:
    out.append(f"PBQP_CHECKOUT={target}")
p.write_text("\n".join(out) + "\n", encoding="utf-8")
PY
  restore_needed=1
  mv -f "$rollback_dir/next.env" "$ENV_FILE"
  rc config --quiet
  rc up -d --no-deps --no-build --wait proof-desk
fi

echo "==> Step 4: Verify loopback and public endpoints"
for ep in "/desk/stats" "/desk/head" "/desk/live.json" "/desk/surplus" "/feed.atom" "/pbqp/install.sh"; do
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "[dry-run] curl -fsS -o /dev/null http://127.0.0.1:8099${ep}"
  else
    curl -fsS --max-time 20 -o /dev/null "http://127.0.0.1:8099${ep}"
    echo "    OK loopback ${ep}"
  fi
done
restore_needed=0
if [ "$DRY_RUN" -eq 1 ]; then
  echo "[dry-run] curl -fsS ${DESK_URL}/desk/head"
else
  curl -fsS -o /dev/null "${DESK_URL}/desk/head"
  echo "    OK public ${DESK_URL}/desk/head"
fi
echo "DONE: proof-desk running ${COMMIT} (${TARGET_DIR})."
