#!/usr/bin/env bash
# Offline check of the two Library modules against the installed project pins.
set -eu
cd "$(dirname "$0")"
project=$PWD
pin=$(<lean-toolchain)
install=${ELAN_HOME:-$HOME/.elan}/toolchains/${pin/\//--}
bin=${install/:/---}/bin
if [[ ! -x "$bin/lean" || ! -x "$bin/leanchecker" ]]; then
  printf 'Missing local Lean toolchain %s\n' "$pin" >&2
  exit 1
fi
export PATH="$bin:$PATH"
"$bin/lean" --version

scratch=$(mktemp -d "${TMPDIR:-/tmp}/uniform-languages.XXXXXXXX")
trap 'rm -rf -- "$scratch"' EXIT
math=.lake/packages/mathlib
cache=$project/$math/.lake/build/lib/lean
build=$project/.lake/build/lib/lean
# Lean resolves the top-level namespace before searching for a submodule. Link
# cached siblings into a sparse overlay and compile only its missing interfaces.
mkdir -p "$scratch/Mathlib/Computability/TuringMachine" "$scratch/Mathlib/Data" "$scratch/PEqualBQP/Defs" "$scratch/PEqualBQP/Library"
for dir in Mathlib Mathlib/Computability Mathlib/Computability/TuringMachine Mathlib/Data; do
  for entry in "$cache/$dir"/*; do
    [[ -e "$entry" && ! -e "$scratch/$dir/${entry##*/}" ]] || continue
    ln -s "$entry" "$scratch/$dir/"
  done
done
for entry in "$build/PEqualBQP/Defs"/*; do
  [[ -e "$entry" ]] || continue
  base=${entry##*/}
  [[ $base == UniformLanguages.* ]] && continue
  ln -s "$entry" "$scratch/PEqualBQP/Defs/"
done
export LEAN_PATH=$scratch:$build
for path in "$project"/.lake/packages/*/.lake/build/lib/lean; do
  LEAN_PATH=$LEAN_PATH:$path
done

for mod in Mathlib/Data/PFun Mathlib/Computability/Language Mathlib/Computability/StateTransition \
    Mathlib/Computability/TuringMachine/Tape Mathlib/Computability/TuringMachine/PostTuringMachine; do
  [[ ! -f "$cache/$mod.olean" ]] || continue
  # A partial cache can contain sidecars without the public .olean. Keep every
  # compiler output local even in that case.
  for sidecar in "$scratch/$mod".*; do
    if [[ -L "$sidecar" ]]; then unlink "$sidecar"; fi
  done
  "$bin/lean" -R "$math" -o "$scratch/$mod.olean" "$math/$mod.lean"
done
"$bin/lean" -DwarningAsError=true -o "$scratch/PEqualBQP/Defs/UniformLanguages.olean" "PEqualBQP/Defs/UniformLanguages.lean"
"$bin/leanchecker" -v "PEqualBQP.Defs.UniformLanguages"
for name in UniformLanguages UniformLanguagesExamples; do
  mod=PEqualBQP/Library/$name
  "$bin/lean" -DwarningAsError=true -o "$scratch/$mod.olean" "$mod.lean"
  "$bin/leanchecker" -v "PEqualBQP.Library.$name"
done

"$bin/lean" -DwarningAsError=true --stdin <<'LEAN'
import PEqualBQP.Library.UniformLanguagesExamples
import Lean.Util.CollectAxioms
open Lean PEqualBQP.UniformLanguages
run_cmd
  for thm in [``Description.code_injective, ``Nand.toggle_eq_not_after_ccx,
              ``QGate.mat_unitary, ``acceptance_mem_unitInterval,
              ``compile_run, ``compile_acceptance, ``uniformNand_subset_BQP,
              ``Examples.firstBit_in_P, ``Examples.firstBit_in_BQP] do
    let axioms ← collectAxioms thm
    unless axioms.all (#[``propext, ``Classical.choice, ``Quot.sound].contains ·) do
      throwError "{thm} has unexpected axioms {axioms}"
    logInfo m!"{thm}  {axioms}"
LEAN
du -sh "$scratch"
