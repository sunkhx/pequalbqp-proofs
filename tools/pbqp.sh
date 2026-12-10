#!/usr/bin/env bash
# Reference local & desk workflow script for pequalbqp-proofs, mirroring open-goat/pequalnp-proofs tools/pnp.sh.
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LEAN_DIR="$ROOT/lean"
UNITS_FILE="$ROOT/units/season-1.json"

export PATH="$HOME/.elan/bin:$PATH"

usage() {
  cat <<'USAGE'
tools/pbqp.sh setup | list [--program PROGRAM] [--level LEVEL]
tools/pbqp.sh next [--unit UNIT | --proof-of UNIT] [--hard] [--program PROGRAM] [--level LEVEL]
                   [--kind prove|refute|cut|value|search] [--refute|--reduce]
tools/pbqp.sh take UNIT [--refute|--reduce]
tools/pbqp.sh value UNIT K | search UNIT found CODE | search UNIT exhausted
tools/pbqp.sh tidy UNIT [--refute|--reduce]  (remove Lean comments, keep the quantum claim)
tools/pbqp.sh check UNIT [--refute|--reduce] [--allow-sorry]  (draft only with --allow-sorry)
tools/pbqp.sh submit UNIT [--refute|--reduce] [--open|--send] [--same-repo] [--unleased] [--forecast 0..100]

For scored assignments, set PBQP_DESK_URL and run tools/pbqp.sh login.
Without a Desk URL, next and take are local practice and earn no points.
--hard prefers harder available work; --level is strict. --kind cut selects a reduction.
--proof-of needs a configured Desk and the checked bytes already in this clone.
It shares a unit only after each live holder's 30-minute head start; no extra capacity.
Remote next and take also accept --another and --model MODEL.
tools/pbqp.sh lease ID | beat ID | release ID REASON | handback ID REASON  (ID = lease ID or local unit ID)
tools/pbqp.sh leaderboard
tools/pbqp.sh profile {x|linkedin} --set HANDLE | --clear  (public attribution; old copies may remain)

Start from the current target branch. A new reduction takes the first locally free
number (1–999). Repeating take --reduce resumes the saved file for that unit.
check UNIT uses the last selected mode. Keep renewing with beat UNIT while working.
submit UNIT --send publishes only your checked file on a branch of your fork,
renews the lease, opens the PR and hands the unit back. Retry after a lost reply.
Add --same-repo only if you have direct push access and cannot fork your own repository.
For an already published branch, submit previews the PR; --open creates it.
Use --unleased for zero proof points. Optional on release or scored submission:
--forecast NN gives your percent probability of P = BQP (one award per rolling hour).
Integer claims use canonical ASCII decimals 0–9999.
Each search unit leases one frozen [lo,hi) range. A found claim proves one code;
an exhausted proof excludes every code in the range. To release with a run report,
use release UNIT exhausted PROGRAM_SHA256 (lowercase hex). The Desk records this
as self-reported evidence; a formal result requires a checked Lean file.
USAGE
}

cmd_setup() {
  for bin in git python3 node lake; do
    if ! command -v "$bin" >/dev/null 2>&1; then
      echo "MISSING: $bin (install elan for lake, Node.js 20+ for node, Python 3)" >&2
      exit 1
    fi
  done
  echo "OK: git, python3, node, lake ($(lake --version | head -1))"
  if [ ! -f "$LEAN_DIR/.lake/packages/mathlib/.lake/build/lib/lean/Mathlib/Data/Complex/Basic.olean" ] || \
     [ ! -f "$LEAN_DIR/.lake/packages/mathlib/.lake/build/lib/lean/Mathlib/Computability/TuringMachine/PostTuringMachine.olean" ]; then
    echo "Fetching prebuilt Mathlib cache for PEqualBQP.Defs + core tactics (never runs lake update)..."
    (cd "$LEAN_DIR" && lake exe cache get \
      Mathlib.Data.Complex.Basic \
      Mathlib.Analysis.SpecialFunctions.Pow.Real \
      Mathlib.LinearAlgebra.Matrix.Notation \
      Mathlib.LinearAlgebra.UnitaryGroup \
      Mathlib.Data.Matrix.Basic \
      Mathlib.Algebra.BigOperators.Fin \
      Mathlib.Computability.Language \
      Mathlib.Computability.TuringMachine.PostTuringMachine \
      Mathlib.Tactic.FinCases \
      Mathlib.Tactic.Ring \
      Mathlib.Tactic.NormNum)
  else
    echo "OK: prebuilt Mathlib cache present"
  fi
  echo "Building PEqualBQP.Defs and checklemma..."
  (cd "$LEAN_DIR" && "$ROOT/tools/bin/lake" build PEqualBQP.Defs checklemma)
  echo "SETUP COMPLETE."
}

cmd_list() {
  python3 -I - "$UNITS_FILE" "$ROOT" "$@" <<'PY'
import json, os, sys
units_file, root = sys.argv[1:3]
args = sys.argv[3:]
prog = level = None
i = 0
while i < len(args):
    if args[i] == "--program" and i + 1 < len(args): prog = args[i + 1]; i += 2
    elif args[i] == "--level" and i + 1 < len(args): level = args[i + 1]; i += 2
    else: i += 1
data = json.load(open(units_file, encoding="utf-8"))
print(f"{'ID':10} {'PROG':5} {'LEVEL':7} {'STATUS':8} {'STATEMENT'}")
print("-" * 92)
for u in data["units"]:
    if prog and u["program"] != prog: continue
    if level and u["level"] != level: continue
    slug = u["id"].removeprefix("L-").replace("-", "_")
    p = os.path.join(root, "lean", "PEqualBQP", "Outside", f"L_{slug}.lean")
    st = "written" if os.path.exists(p) else "open"
    stmt = u["statement"]
    if len(stmt) > 64: stmt = stmt[:61] + "..."
    print(f"{u['id']:10} {u['program']:5} {u['level']:7} {st:8} {stmt}")
PY
}

cmd="${1:-}"
[ -n "$cmd" ] || { usage; exit 1; }
shift
case "$cmd" in
  -h|--help|help) usage ;;
  setup) cmd_setup "$@" ;;
  list) cmd_list "$@" ;;
  handback)
    exec python3 -I "$ROOT/tools/desk_client.py" release "$@" ;;
  login|check-fork|lease|beat|release|leaderboard|profile|next|take|value|search|check|tidy|submit)
    exec python3 -I "$ROOT/tools/desk_client.py" "$cmd" "$@" ;;
  *) usage; exit 1 ;;
esac
