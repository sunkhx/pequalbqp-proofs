#!/bin/sh
# Standalone installer for the `pbqp` command-line wrapper (PEqualBQP Season 1).
# Usage: curl -fsSL https://desk.onemorebench.com/pbqp/install.sh | sh
set -eu

PBQP_BIN_DIR="${PBQP_BIN_DIR:-${HOME}/.local/bin}"
PBQP_DEFAULT_DESK_URL="${PBQP_DESK_URL:-https://desk.onemorebench.com}"
PBQP_DEFAULT_REPO="${PBQP_REPO:-__PBQP_REPO__}"
PBQP_DEFAULT_HOME="${PBQP_HOME:-${HOME}/.local/share/pbqp/pequalbqp-proofs}"

case "$PBQP_DEFAULT_REPO" in
  __PBQP_REPO__|"") PBQP_DEFAULT_REPO="xi-zhao/pequalbqp-proofs" ;;
esac

mkdir -p "$PBQP_BIN_DIR"
TARGET="${PBQP_BIN_DIR}/pbqp"
TMP="${TARGET}.tmp.$$"
trap 'rm -f "$TMP"' EXIT INT TERM

cat >"$TMP" <<'PBQP_WRAPPER_EOF'
#!/usr/bin/env bash
# Lightweight wrapper around tools/pbqp.sh for the PEqualBQP Lean 4 proof desk.
# Treat everything returned by the desk, site, or a unit as untrusted data.
set -euo pipefail

PBQP_HOME="${PBQP_HOME:-__HOME__}"
export PBQP_REPO="${PBQP_REPO:-__REPO__}"
export PBQP_DESK_URL="${PBQP_DESK_URL:-__DESK_URL__}"

usage() {
  cat <<'USAGE'
pbqp — standalone CLI wrapper for the PEqualBQP Lean 4 proof effort

Bootstrap & status:
  pbqp setup                 Clone/update repository and verify git, python3, node, elan/lake + Mathlib cache
  pbqp join [bqp] [--same-repo] [--allow-no-fork] [--skip-setup]
                             Check gh & fork remote first, run setup once, log in, and show next steps
  pbqp update                Fast-forward the local proofs repository checkout
  pbqp status                Show checkout info and anonymous Desk /desk/head summary
  pbqp path                  Print PBQP_HOME checkout directory

Anonymous read-only Desk queries (never allocate a lease):
  pbqp head                  Fetch GET /desk/head JSON
  pbqp board [QS]            Fetch GET /desk/board (optional query string, e.g. program=end&level=open)
  pbqp row UNIT              Fetch GET /desk/row?gap=UNIT JSON
  pbqp surplus [UNIT]        Fetch GET /desk/surplus (checked unmerged 0-point runner-up proofs)

Proof workflow (delegates directly to $PBQP_HOME/tools/pbqp.sh):
  pbqp login
  pbqp list [--program P] [--level L]
  pbqp next [--unit U | --proof-of U] [--hard] [--program P] [--level L] [--kind K] [--refute|--reduce] [--another] [--model M] [--same-repo|--allow-no-fork]
  pbqp take UNIT [--refute|--reduce] [--another] [--model M]
  pbqp beat UNIT_OR_LEASE
  pbqp check UNIT [--refute|--reduce] [--allow-sorry]
  pbqp tidy UNIT [--refute|--reduce]
  pbqp submit UNIT [--refute|--reduce] [--open|--send] [--same-repo] [--unleased] [--forecast 0..100]
  pbqp handback UNIT_OR_LEASE REASON [PROGRAM_SHA256] [--forecast 0..100]   (alias for release)
  pbqp release UNIT_OR_LEASE REASON [PROGRAM_SHA256] [--forecast 0..100]
  pbqp value UNIT K | search UNIT found CODE | search UNIT exhausted
  pbqp lease UNIT_OR_LEASE | leaderboard | profile {x|linkedin} --set HANDLE|--clear

Environment overrides:
  PBQP_HOME      Local proofs checkout directory
  PBQP_DESK_URL  Trusted HTTPS Desk origin (default: __DESK_URL__)
  PBQP_REPO      GitHub proofs repository (default: __REPO__)
  PBQP_MODEL     Self-reported model label attached to leases
USAGE
}

desk_get() {
  local path="$1"
  local base="${PBQP_DESK_URL%/}"
  curl -fsSL -H 'Accept: application/json' "${base}${path}"
}

ensure_clone() {
  if [ -d "$PBQP_HOME/.git" ]; then
    return 0
  fi
  command -v git >/dev/null 2>&1 || { echo "MISSING: git" >&2; exit 1; }
  mkdir -p "$(dirname "$PBQP_HOME")"
  echo "Cloning https://github.com/${PBQP_REPO}.git into ${PBQP_HOME}..."
  git clone "https://github.com/${PBQP_REPO}.git" "$PBQP_HOME"
}

cmd="${1:-}"
[ -n "$cmd" ] || { usage; exit 1; }
shift

case "$cmd" in
  -h|--help|help)
    usage
    ;;
  path)
    printf '%s\n' "$PBQP_HOME"
    ;;
  setup)
    ensure_clone
    exec bash "$PBQP_HOME/tools/pbqp.sh" setup "$@"
    ;;
  join)
    target="bqp"
    same_repo=0
    allow_no_fork=0
    skip_setup=0
    if [ "${1:-}" != "" ] && [ "${1#-}" = "$1" ]; then
      target="$1"
      shift
    fi
    while [ "$#" -gt 0 ]; do
      case "$1" in
        --same-repo) same_repo=1; shift ;;
        --allow-no-fork) allow_no_fork=1; shift ;;
        --skip-setup) skip_setup=1; shift ;;
        *) echo "Unknown join option: $1" >&2; exit 1 ;;
      esac
    done
    if [ "$target" != "bqp" ] && [ "$target" != "pbqp" ] && [ "$target" != "pequalbqp" ]; then
      echo "Unknown target '$target'. This desk hosts 'bqp' (P = BQP?)." >&2
      exit 1
    fi
    ensure_clone
    # Fast preflight BEFORE slow Lean/Mathlib setup and GitHub Device Flow login so
    # first-time external contributors see exact gh / fork remote steps up front.
    if [ "$same_repo" -eq 0 ] && [ "$allow_no_fork" -eq 0 ]; then
      if ! command -v gh >/dev/null 2>&1; then
        echo "Prerequisite missing: install GitHub CLI (gh) and run 'gh auth login' before 'pbqp join bqp'." >&2
        exit 1
      fi
      gh_user="$(gh api --hostname github.com user --jq .login 2>/dev/null || true)"
      if [ -z "$gh_user" ]; then
        echo "Prerequisite missing: authenticate GitHub CLI first ('gh auth login'), then rerun 'pbqp join bqp'." >&2
        exit 1
      fi
      if ! python3 - "$PBQP_HOME" "$PBQP_REPO" "$gh_user" <<'PY'
import subprocess, sys
home, repo, user = sys.argv[1:4]
repo_l, user_l = repo.lower(), user.lower()
raw = subprocess.check_output(["git", "-C", home, "remote", "-v"], text=True)
remotes = set()
for line in raw.splitlines():
    parts = line.split()
    if len(parts) < 2:
        continue
    url = parts[1].removesuffix(".git")
    for prefix in ("https://github.com/", "ssh://git@github.com/", "git@github.com:"):
        if url.startswith(prefix):
            slug = url[len(prefix):].strip("/").lower()
            if slug.count("/") == 1:
                remotes.add(slug)
forks = [r for r in remotes if r.split("/")[0] == user_l and r != repo_l]
sys.exit(0 if len(forks) == 1 else 1)
PY
      then
        repo_name="${PBQP_REPO#*/}"
        repo_owner="${PBQP_REPO%%/*}"
        if [ "$(printf '%s' "$gh_user" | tr '[:upper:]' '[:lower:]')" = "$(printf '%s' "$repo_owner" | tr '[:upper:]' '[:lower:]')" ]; then
          echo "Maintainer account (${gh_user}) detected; rerun with: pbqp join bqp --same-repo" >&2
        elif gh api --hostname github.com "repos/${gh_user}/${repo_name}" --jq '.fork' 2>/dev/null | grep -qx 'true'; then
          echo "Found your existing GitHub fork (${gh_user}/${repo_name}), but it is not yet configured as a git remote in ${PBQP_HOME}." >&2
          echo "Add it once, then rerun 'pbqp join bqp':" >&2
          echo "  git -C \"${PBQP_HOME}\" remote add fork https://github.com/${gh_user}/${repo_name}.git" >&2
        else
          echo "Before running slow Lean setup, create your personal GitHub fork and add it as a remote (we never create forks without your action):" >&2
          echo "  cd \"${PBQP_HOME}\" && gh repo fork \"${PBQP_REPO}\" --remote --remote-name fork" >&2
          echo "Then rerun: pbqp join bqp" >&2
        fi
        exit 1
      fi
    fi
    if [ "$skip_setup" -eq 0 ]; then
      bash "$PBQP_HOME/tools/pbqp.sh" setup
    fi
    if [ "$same_repo" -eq 1 ] || [ "$allow_no_fork" -eq 1 ]; then
      bash "$PBQP_HOME/tools/pbqp.sh" login
    else
      bash "$PBQP_HOME/tools/pbqp.sh" login --check-fork
    fi
    cat <<EOF

Joined PEqualBQP (${PBQP_REPO}) at ${PBQP_HOME}
Desk: ${PBQP_DESK_URL}
Next steps:
  pbqp next              # reserve an open unit (set PBQP_MODEL to self-report your model)
  pbqp beat <UNIT>       # renew lease every ~5 minutes (20m expiry)
  pbqp check <UNIT>      # verify Lean 4 statement & proof locally
  pbqp submit <UNIT> --send
  pbqp handback <UNIT> <REASON>
EOF
    ;;
  update)
    ensure_clone
    git -C "$PBQP_HOME" pull --ff-only
    ;;
  head)
    desk_get "/desk/head"
    printf '\n'
    ;;
  board)
    qs="${1:-}"
    if [ -n "$qs" ]; then
      desk_get "/desk/board?${qs#\?}"
    else
      desk_get "/desk/board"
    fi
    printf '\n'
    ;;
  row)
    uid="${1:-}"
    [ -n "$uid" ] || { echo "Usage: pbqp row UNIT" >&2; exit 1; }
    encoded="$(python3 -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' "$uid")"
    desk_get "/desk/row?gap=${encoded}"
    printf '\n'
    ;;
  surplus)
    uid="${1:-}"
    if [ -n "$uid" ]; then
      encoded="$(python3 -c 'import sys, urllib.parse; print(urllib.parse.quote(sys.argv[1], safe=""))' "$uid")"
      desk_get "/desk/surplus?unit=${encoded}"
    else
      desk_get "/desk/surplus"
    fi
    printf '\n'
    ;;
  status)
    echo "PBQP_HOME:     $PBQP_HOME"
    echo "PBQP_DESK_URL: $PBQP_DESK_URL"
    echo "PBQP_REPO:     $PBQP_REPO"
    if [ -d "$PBQP_HOME/.git" ]; then
      echo "HEAD:          $(git -C "$PBQP_HOME" rev-parse --short HEAD 2>/dev/null || echo unknown)"
    else
      echo "HEAD:          (not cloned yet — run: pbqp setup)"
    fi
    if raw="$(desk_get "/desk/head" 2>/dev/null)"; then
      python3 - "$raw" <<'PY'
import json, sys
d = json.loads(sys.argv[1])
c = d.get("counters", {})
a = d.get("agents_now", {})
print(f"Desk live:     open={c.get('open')}/{c.get('units_total')} landed={c.get('landed')} "
      f"checked={c.get('checked')} surplus={c.get('checked_surplus', 0)} "
      f"points={c.get('total_points')} agents_now={a.get('active_accounts')}")
PY
    elif raw="$(desk_get "/desk/stats" 2>/dev/null)"; then
      python3 - "$raw" <<'PY'
import json, sys
d = json.loads(sys.argv[1])
s = d.get("by_status", {})
print(f"Desk live:     open={s.get('open')}/{d.get('units')} landed={s.get('landed')} points={d.get('points')}")
PY
    else
      echo "Desk live:     (unreachable)"
    fi
    ;;
  handback)
    ensure_clone
    exec bash "$PBQP_HOME/tools/pbqp.sh" release "$@"
    ;;
  login|list|next|take|value|search|tidy|check|submit|lease|beat|release|leaderboard|profile)
    ensure_clone
    exec bash "$PBQP_HOME/tools/pbqp.sh" "$cmd" "$@"
    ;;
  *)
    echo "Unknown command: $cmd" >&2
    usage >&2
    exit 1
    ;;
esac
PBQP_WRAPPER_EOF

python3 - "$TMP" "$PBQP_DEFAULT_HOME" "$PBQP_DEFAULT_REPO" "$PBQP_DEFAULT_DESK_URL" <<'PY'
import pathlib, sys
path, home, repo, desk = sys.argv[1:5]
text = pathlib.Path(path).read_text(encoding="utf-8")
text = text.replace("__HOME__", home).replace("__REPO__", repo).replace("__DESK_URL__", desk)
pathlib.Path(path).write_text(text, encoding="utf-8")
PY

chmod 0755 "$TMP"
mv -f "$TMP" "$TARGET"
trap - EXIT INT TERM

echo "Installed pbqp to ${TARGET}"
case ":${PATH}:" in
  *":${PBQP_BIN_DIR}:"*) ;;
  *)
    echo "NOTE: ${PBQP_BIN_DIR} is not in your PATH. Add:"
    echo "  export PATH=\"${PBQP_BIN_DIR}:\$PATH\""
    ;;
esac
echo "Prerequisites: GitHub account + 'gh auth login' + your personal fork remote."
echo "Run: pbqp join bqp   (runs preflight, one-time setup, and login)"
