#!/usr/bin/env bash
# Reference local & desk workflow script for pequalbqp-proofs, mirroring open-goat/pequalnp-proofs tools/pnp.sh.
#
set -euo pipefail

ROOT="$(cd "$(dirname "$0")/.." && pwd)"
LEAN_DIR="$ROOT/lean"
UNITS_FILE="$ROOT/units/season-1.json"
STATE_DIR="$ROOT/.pbqp-state"

export PATH="$HOME/.elan/bin:$PATH"

usage() {
  cat <<'USAGE'
tools/pbqp.sh setup | list [--program PROGRAM] [--level LEVEL]
tools/pbqp.sh next [--program PROGRAM] [--level LEVEL]
tools/pbqp.sh take UNIT [--refute|--reduce]
tools/pbqp.sh check UNIT [--refute|--reduce]

For scored assignments, set PBQP_DESK_URL and run tools/pbqp.sh login.
Without a Desk URL, next and take are local practice and earn no points.
Remote next and take also accept --another and --model MODEL.
tools/pbqp.sh lease ID | beat ID | release ID REASON  (ID = lease ID or local unit ID)
tools/pbqp.sh leaderboard
USAGE
}

unit_rel_and_mod() {
  local uid="$1" mode="${2:-check}"
  local slug
  slug="$(printf '%s' "$uid" | sed 's/^L-//; s/-/_/g')"
  if [ "$mode" = "reduce" ]; then
    printf 'lean/PEqualBQP/Outside/R_%s_1.lean\tPEqualBQP.Outside.R_%s_1\n' "$slug" "$slug"
  else
    printf 'lean/PEqualBQP/Outside/L_%s.lean\tPEqualBQP.Outside.L_%s\n' "$slug" "$slug"
  fi
}

cmd_setup() {
  for bin in git python3 node lake; do
    if ! command -v "$bin" >/dev/null 2>&1; then
      echo "MISSING: $bin (install elan for lake, Node.js 20+ for node, Python 3)" >&2
      exit 1
    fi
  done
  echo "OK: git, python3, node, lake ($(lake --version | head -1))"
  if [ ! -f "$LEAN_DIR/.lake/packages/mathlib/.lake/build/lib/lean/Mathlib/Data/Complex/Basic.olean" ]; then
    echo "Fetching prebuilt Mathlib cache for PEqualBQP.Defs + core tactics (never runs lake update)..."
    (cd "$LEAN_DIR" && lake exe cache get \
      Mathlib.Data.Complex.Basic \
      Mathlib.Analysis.SpecialFunctions.Pow.Real \
      Mathlib.LinearAlgebra.Matrix.Notation \
      Mathlib.LinearAlgebra.UnitaryGroup \
      Mathlib.Data.Matrix.Basic \
      Mathlib.Algebra.BigOperators.Fin \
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
  python3 - "$UNITS_FILE" "$ROOT" "$@" <<'PY'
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

cmd_take() {
  local uid="$1"; shift
  local mode="check"
  while [ $# -gt 0 ]; do
    case "$1" in
      --refute) mode="refute" ;;
      --reduce) mode="reduce" ;;
      *) echo "Unknown flag: $1" >&2; exit 2 ;;
    esac
    shift
  done
  python3 - "$UNITS_FILE" "$ROOT" "$STATE_DIR" "$uid" "$mode" <<'PY'
import json, os, sys
units_file, root, state_dir, uid, mode = sys.argv[1:6]
data = json.load(open(units_file, encoding="utf-8"))
u = next((x for x in data["units"] if x["id"] == uid), None)
if not u:
    print(f"ERROR: unknown unit {uid}", file=sys.stderr); sys.exit(1)
if mode == "reduce" and not u.get("reductions"):
    print(f"ERROR: unit {uid} is not open to reductions", file=sys.stderr); sys.exit(1)
if mode == "refute" and not (u.get("refutation") or u["kind"] == "refute"):
    print(f"ERROR: unit {uid} has no posted refutation", file=sys.stderr); sys.exit(1)

slug = uid.removeprefix("L-").replace("-", "_")
if mode == "reduce":
    rel = f"lean/PEqualBQP/Outside/R_{slug}_1.lean"
    mod = f"PEqualBQP.Outside.R_{slug}_1"
    goal = f"Prop1 → Prop2 → ({u['statement']})"
else:
    rel = f"lean/PEqualBQP/Outside/L_{slug}.lean"
    mod = f"PEqualBQP.Outside.L_{slug}"
    goal = f"¬ ({u['statement']})" if mode == "refute" else u["statement"]

abs_path = os.path.join(root, rel)
imports = ["Mathlib.Tactic.FinCases", "Mathlib.Tactic.Ring", "Mathlib.Tactic.NormNum"] + list(u.get("imports") or ["PEqualBQP.Defs"])
os.makedirs(os.path.dirname(abs_path), exist_ok=True)
try:
    proof = open(abs_path, "x", encoding="utf-8", newline="\n")
except FileExistsError:
    status = "existing file kept"
else:
    with proof as f:
        for imp in imports:
            f.write(f"import {imp}\n")
        f.write("\n")
        if mode != "reduce":
            f.write(f"namespace {mod}\n\nend {mod}\n\n")
        f.write(f"theorem {mod} : ({goal}) := by\n  sorry\n")
    status = "skeleton written"

# Always record the authoritative base statement (check-lean.mjs negates it for `refute`).
os.makedirs(state_dir, exist_ok=True)
stmt_path = os.path.join(state_dir, f"{uid}.stmt")
with open(stmt_path, "w", encoding="utf-8", newline="\n") as f:
    f.write(u["statement"])
meta_path = os.path.join(state_dir, f"{uid}.json")
json.dump({"unit": u, "file": rel, "module": mod, "mode": mode, "statement_file": stmt_path},
          open(meta_path, "w", encoding="utf-8"), indent=2)

print(f"UNIT      {uid} ({u['program']} · {u['level']} · {mode})")
print(f"FILE      {rel} ({status})")
print(f"STATEMENT {u['statement']}")
if u.get("context"): print(f"CONTEXT   {u['context']}")
if u.get("sketch"):  print(f"SKETCH    {u['sketch']}")
print(f"NEXT      Edit {rel}, then run: tools/pbqp.sh check {uid}" + (f" --{mode}" if mode != "check" else ""))
PY
}

cmd_next() {
  local uid
  uid="$(python3 - "$UNITS_FILE" "$ROOT" "$@" <<'PY'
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
for u in data["units"]:
    if prog and u["program"] != prog: continue
    if level and u["level"] != level: continue
    slug = u["id"].removeprefix("L-").replace("-", "_")
    p = os.path.join(root, "lean", "PEqualBQP", "Outside", f"L_{slug}.lean")
    if not os.path.exists(p):
        print(u["id"]); sys.exit(0)
sys.exit(1)
PY
)" || { echo "No matching open unit left in $UNITS_FILE." >&2; exit 1; }
  cmd_take "$uid"
}

cmd_check() {
  local uid="$1"; shift
  local mode="check"
  while [ $# -gt 0 ]; do
    case "$1" in
      --refute) mode="refute" ;;
      --reduce) mode="reduce" ;;
      *) echo "Unknown flag: $1" >&2; exit 2 ;;
    esac
    shift
  done
  local meta_path="$STATE_DIR/$uid.json"
  # Refresh the recorded path and statement when switching between a proof and a reduction.
  if [ "$mode" = check ]; then
    cmd_take "$uid" >/dev/null
  else
    cmd_take "$uid" "--$mode" >/dev/null
  fi
  local rel stmt_file imports_str
  rel="$(python3 -c "import json,sys; d=json.load(open(sys.argv[1])); print(d['file'])" "$meta_path")"
  stmt_file="$(python3 -c "import json,sys; d=json.load(open(sys.argv[1])); print(d['statement_file'])" "$meta_path")"
  imports_str="$(python3 -c "import json,sys; d=json.load(open(sys.argv[1])); print(' '.join(d['unit'].get('imports') or ['PEqualBQP.Defs']))" "$meta_path")"

  echo "==> [1/2] Plain-file guard (tools/file-guard.py)"
  # shellcheck disable=SC2086
  python3 "$ROOT/tools/file-guard.py" "$ROOT/$rel" $imports_str
  echo "GUARD OK: plain-file rules passed."

  echo "==> [2/2] Authoritative Lean 4 kernel checker (tools/check-lean.mjs $mode)"
  node "$ROOT/tools/check-lean.mjs" "$ROOT/$rel" "$stmt_file" "$mode"
}

cmd="${1:-}"
[ -n "$cmd" ] || { usage; exit 1; }
shift
case "$cmd" in
  -h|--help|help) usage ;;
  setup) cmd_setup "$@" ;;
  list)  cmd_list "$@" ;;
  login|lease|beat|release|leaderboard) exec python3 -I "$ROOT/tools/desk_client.py" "$cmd" "$@" ;;
  next|take)
    if [ -n "${PBQP_DESK_URL:-}" ]; then
      exec python3 -I "$ROOT/tools/desk_client.py" "$cmd" "$@"
    fi
    echo 'Local practice (no Desk lease, no points).' >&2
    if [ "$cmd" = next ]; then
      cmd_next "$@"
    else
      [ $# -ge 1 ] || { usage >&2; exit 2; }
      cmd_take "$@"
    fi ;;
  __skeleton) cmd_take "$@" ;;  # Called after desk_client.py validates the assignment.
  check) [ $# -ge 1 ] || { echo "usage: tools/pbqp.sh check <unit-id> [--refute|--reduce]" >&2; exit 2; }; cmd_check "$@" ;;
  *) usage; exit 1 ;;
esac
