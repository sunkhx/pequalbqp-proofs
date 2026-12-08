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
BACKUP_NAME="pre-upgrade-${SHORT}-${STAMP}.sqlite"

run() {
  if [ "$DRY_RUN" -eq 1 ]; then
    printf '[dry-run] %s\n' "$*"
  else
    "$@"
  fi
}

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

echo "==> Step 2: Online SQLite backup (never run init on an existing season!)"
run mkdir -p "$BACKUP_DIR"
if [ "$DRY_RUN" -eq 1 ]; then
  echo "[dry-run] rc run --rm --no-deps -T proof-desk backup /var/lib/pequalbqp/${BACKUP_NAME}"
else
  rc run --rm --no-deps -T proof-desk backup "/var/lib/pequalbqp/${BACKUP_NAME}"
  if [ -f "${PROOFS_ROOT}/state/${BACKUP_NAME}" ]; then
    mv -n "${PROOFS_ROOT}/state/${BACKUP_NAME}" "${BACKUP_DIR}/${BACKUP_NAME}"
    chmod 0600 "${BACKUP_DIR}/${BACKUP_NAME}"
    echo "    Backup saved to ${BACKUP_DIR}/${BACKUP_NAME}"
  fi
fi

echo "==> Step 3: Validate Compose config (never printing expanded secrets)"
if [ "$DRY_RUN" -eq 1 ]; then
  echo "[dry-run] Update PBQP_CHECKOUT=${TARGET_DIR} in ${DEPLOY_DIR}/.proof-desk.env"
  echo "[dry-run] rc config --quiet"
  echo "[dry-run] rc up -d --no-deps --no-build --wait proof-desk"
else
  ENV_FILE="${DEPLOY_DIR}/.proof-desk.env"
  [ -f "$ENV_FILE" ] || { echo "ERROR: Missing ${ENV_FILE}" >&2; exit 1; }
  python3 - "$ENV_FILE" "$TARGET_DIR" <<'PY'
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
  rc config --quiet
  rc up -d --no-deps --no-build --wait proof-desk
fi

echo "==> Step 4: Verify loopback and public endpoints"
for ep in "/desk/stats" "/desk/head" "/desk/live.json" "/desk/surplus" "/feed.atom" "/pbqp/install.sh"; do
  if [ "$DRY_RUN" -eq 1 ]; then
    echo "[dry-run] curl -fsS -o /dev/null http://127.0.0.1:8099${ep}"
  else
    curl -fsS -o /dev/null "http://127.0.0.1:8099${ep}"
    echo "    OK loopback ${ep}"
  fi
done
if [ "$DRY_RUN" -eq 1 ]; then
  echo "[dry-run] curl -fsS ${DESK_URL}/desk/head"
else
  curl -fsS -o /dev/null "${DESK_URL}/desk/head"
  echo "    OK public ${DESK_URL}/desk/head"
fi
echo "DONE: proof-desk running ${COMMIT} (${TARGET_DIR})."
