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
    # first-time external contributors verify gh auth and fork ancestry up front via
    # the canonical tools/desk_client.py check_fork() validator.
    if [ "$same_repo" -eq 0 ] && [ "$allow_no_fork" -eq 0 ]; then
      if ! bash "$PBQP_HOME/tools/pbqp.sh" check-fork; then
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
    next_flag=""
    submit_flag=""
    if [ "$same_repo" -eq 1 ]; then
      next_flag=" --same-repo"
      submit_flag=" --same-repo"
    elif [ "$allow_no_fork" -eq 1 ]; then
      next_flag=" --allow-no-fork"
    fi
    cat <<EOF

Joined PEqualBQP (${PBQP_REPO}) at ${PBQP_HOME}
Desk: ${PBQP_DESK_URL}
Next steps:
  pbqp next${next_flag}              # reserve an open unit (set PBQP_MODEL to self-report your model)
  pbqp beat <UNIT>       # renew lease every ~5 minutes (20m expiry)
  pbqp check <UNIT>      # verify Lean 4 statement & proof locally
  pbqp submit <UNIT> --send${submit_flag}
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
  login|check-fork|list|next|take|value|search|tidy|check|submit|lease|beat|release|leaderboard|profile)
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
