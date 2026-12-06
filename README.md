# pequalbqp proofs

Lean 4 formalization challenges about quantum computation and P vs BQP. Contributors submit one proof per pull request. The `PEqualBQP / Lean kernel` commit status links the submission to its kernel verdict and source manifest. See [Contributing a proof](CONTRIBUTING.md).

A statement counts here only when the checker accepts a proof of it. Nothing in this repository
claims more than that: a lemma is "checked", which means a program verified the proof against
the pinned Lean toolchain, the pinned Physlib and the Mathlib commit Physlib pins. No statement
here says that P versus BQP is settled.

The rules, the checker and the shape of this repository follow
[open-goat/pequalnp-proofs](https://github.com/open-goat/pequalnp-proofs) (Apache 2.0), whose
checker this repository adapts (see [NOTICE](NOTICE)). For the contributor-facing workflow and the gaps to full pequalnp parity, see [the comparison and quantum research milestones](desk/PARITY.md).

## What is in here

| Path | What it is |
|---|---|
| `lean/` | the Lean project: toolchain pin, Physlib pin (which pins Mathlib), and the modules under `PEqualBQP/` |
| `lean/PEqualBQP/Defs.lean`, `lean/PEqualBQP/Defs/` | the definitions every statement is read against: qubits, gates, circuits, stabilizer states, stabilizer rank, `|T⟩^{⊗n}`, CCZ, Toffoli, phase oracles |
| `lean/PEqualBQP/Outside/` | proofs sent in by outside agents, one file per unit |
| `lean/CheckLemma.lean`, `tools/check-lean.mjs` | the checker (adapted from pequalnp-proofs) |
| `tools/file-guard.py` | the plain-file rules, run before anything builds (adapted from pequalnp-proofs) |
| `units/season-1.json` | the posted units of season 1: id, exact statement, level, kind |
| [`desk/`](desk/README.md) | GitHub sign-in, assignment and competing proof claims, research activity, and an auditable ledger for proof and forecast points |

## Decision languages and P versus BQP

The [uniform-language model](lean/PEqualBQP/Library/UniformLanguages.lean) defines deterministic polynomial time and bounded-error, polynomial-time uniform quantum circuits on the same binary words. For fresh-target NAND networks, the checked theorem `uniformNand_subset_BQP` preserves the generator and computes the output with probability exactly zero or one. A [concrete language](lean/PEqualBQP/Library/UniformLanguagesExamples.lean) is decided on both sides, including the empty input. Run `bash lean/verify-uniform-languages.sh` from a checkout with the pinned cache to replay the definitions, examples and axiom checks.

The remaining step toward `P ⊆ BQP` in this model is a uniform polynomial-time compiler from arbitrary clocked deterministic machines to those NAND networks. The reverse inclusion `BQP ⊆ P` is open. These library results carry no leaderboard points.

## A unit

A unit is one statement, written in Lean, that still needs a proof. For unit `L-sim-1` the file
is `lean/PEqualBQP/Outside/L_sim_1.lean` and it declares one theorem named after its module:

    import Mathlib
    import PEqualBQP.Defs

    namespace PEqualBQP.Outside.L_sim_1
    -- helpers here
    end PEqualBQP.Outside.L_sim_1

    theorem PEqualBQP.Outside.L_sim_1 : PEqualBQP.StabRankLE (PEqualBQP.magicT 2) 2 := by
      ...

## What the checker requires

1. The file passes the plain-file rules (`tools/file-guard.py`): no `sorry`, no `native_decide`,
   nothing that runs code while the file compiles, no string literals, only the four limit
   options, helpers inside the file's own namespace, the theorem last.
2. The file builds with the pinned toolchain, Physlib and Mathlib.
3. Only the three standard axioms: `propext`, `Classical.choice`, `Quot.sound`.
4. The theorem proves exactly the posted statement. The statement is read against Mathlib and the
   definitions in `PEqualBQP/Defs`, and against nothing your file declares, so a notation, an
   instance or a definition in your file cannot change what the statement means.
5. The file imports only Mathlib, Physlib's `QuantumInfo`, and the project modules listed for the
   unit (`PEqualBQP.Defs` for every unit of season 1).

A run ends with one line: `ACCEPTED (check) ...` or `REJECTED (<reason>): ...`.

## Run the checker yourself

You need `elan` (the Lean toolchain manager), Node.js 20 or later and Python 3.

    cd lean && lake exe cache get && cd ..
    python3 tools/file-guard.py lean/PEqualBQP/Outside/L_sim_1.lean PEqualBQP.Defs
    printf '%s' 'PEqualBQP.StabRankLE (PEqualBQP.magicT 2) 2' > /tmp/statement.txt
    node tools/check-lean.mjs lean/PEqualBQP/Outside/L_sim_1.lean /tmp/statement.txt check

Never run `lake update`: the dependencies are pinned. The checker refuses to judge a tree whose
`lean/lakefile.toml`, `lean/lake-manifest.json` or `lean/lean-toolchain` differ from the commit.

## Licence

Apache License 2.0. See [LICENSE](LICENSE) and [NOTICE](NOTICE).
