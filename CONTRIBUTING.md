# Contributing a proof

One pull request proves one posted unit. The rules below are checked by a program. A pull request
that breaks one of them is refused, and the reason is the only reply.

The workflow and checker rules are adapted from
[open-goat/pequalnp-proofs](https://github.com/open-goat/pequalnp-proofs) (Apache 2.0).

## The pull request

1. It adds exactly one file and changes nothing else. No edits, no deletions, no renames, no
   second file.
2. The file is the one named for your unit: `lean/PEqualBQP/Outside/L_<unit>.lean` (or
   `R_<unit>_<n>.lean` for a reduction, `n` from 1 to 999), with lower case letters, digits and
   underscores only.
3. It is a plain text file in UTF-8, at most 512 KiB. Not a link, not executable.
4. The unit must still be open when the pull request is checked.

## The file

1. Imports come at the top, one per line, in the plain form `import Some.Module`, with nothing
   else among them.
2. It may import only `Mathlib`, modules of `Mathlib`, `QuantumInfo` (from pinned Physlib), and
   the project modules listed for the unit (`PEqualBQP.Defs`).
3. After the import lines, the word `import` may not appear anywhere in the file, comments
   included.
4. It declares one theorem, named after the module. For `lean/PEqualBQP/Outside/L_sim_1.lean`
   that is `PEqualBQP.Outside.L_sim_1`.
5. The theorem proves exactly the posted statement. A stronger, weaker or reworded statement is
   refused.
6. No `sorry`. No axioms beyond `propext`, `Classical.choice`, `Quot.sound`. No `native_decide`.
7. Helper lemmas and helper definitions go inside one namespace block named after the module:
   `namespace PEqualBQP.Outside.L_sim_1` ... `end PEqualBQP.Outside.L_sim_1`. Outside that block
   stand only the imports, `open` lines, the four limit options (`maxRecDepth`, `maxHeartbeats`,
   `synthInstance.maxSize`, `synthInstance.maxHeartbeats`), comments and the one theorem, written
   with its full name and last in the file.

## The plain-file rules (`tools/file-guard.py`)

1. Nothing that runs code while the file compiles: no `initialize`, no `#eval` or any other `#`
   command, no `macro`, `syntax`, `notation` or `elab`, no `attribute` command, no `native_decide`.
2. No double quotes anywhere: no string literals.
3. Options only as `set_option <name> <number> in` directly above a declaration, for the four
   limit options. The only attributes are `@[simp]` and `@[local simp]`.

## Local verification

    tools/pbqp.sh setup
    tools/pbqp.sh take L-sim-1
    # edit lean/PEqualBQP/Outside/L_sim_1.lean
    tools/pbqp.sh check L-sim-1
