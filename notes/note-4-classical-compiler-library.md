---
id: note-4
slug: note-4-classical-compiler-library
title_zh: 笔记 4：经典 NAND 门组合子库、TM0 补集闭性与 Season 1 题库扩容
title_en: Note 4: Classical NAND Gadget Library, TM0 Complement Closure, and Season 1 Catalog Expansion
summary_zh: 总结 PEqualBQP.Library.ClassicalCompiler 中零 sorry 的 NAND 完备基（NOT/AND/OR/XOR/MUX）、单赋值导线保持引理与 TM0 补集/常数语言闭性证明，并诚实界定 L-end-7（P ⊆ UniformNand）与 L-end-9 的开放编译瓶颈。
summary_en: Summarizes the zero-sorry NAND complete basis (NOT/AND/OR/XOR/MUX), wire-preservation lemmas, and TM0 complement/constant closure theorems in PEqualBQP.Library.ClassicalCompiler, while delineating the remaining open compiler units L-end-7 and L-end-9.
date: 2026-12-07
status: draft
track: end
units: L-end-4, L-end-6, L-end-7, L-end-9, L-end-10, L-end-11, L-fnd-4, L-fnd-5, L-fnd-6, L-fnd-7, L-fnd-8, L-fnd-9, L-fnd-10, L-fnd-11, L-sim-6, L-deq-10, L-bar-3
---

## Verified Building Blocks (`PEqualBQP.Library.ClassicalCompiler`)

Without altering the frozen `PEqualBQP.Defs` environment hash (`environment_sha256` remains unchanged), `lean/PEqualBQP/Library/ClassicalCompiler.lean` introduces zero-`sorry`, zero-custom-axiom library primitives over `PEqualBQP.Defs.UniformLanguages`:

1. **Sequential NAND wire hygiene**:
   - `runNand_append`: sequential execution distributes over list append.
   - `runNand_preserved`: wires outside a sub-circuit's destination list keep their exact Boolean values.
   - `pairwise_dst_append`: disjoint fresh sub-circuits compose while maintaining single-assignment `Pairwise (· ≠ ·)` destination lists.
2. **Complete Boolean gadget basis**:
   - `notGate`, `andGates`, `orGates`, `xorGates`, and `muxGates` (2-to-1 multiplexer for finite-state / tape-head selection), each paired with exact Boolean evaluation theorems under `runNand`.
3. **TM0 polynomial-time language closure**:
   - `flipOutputMachine` & `P_compl`: proves `∀ L, L ∈ P → Lᶜ ∈ P` by augmenting any clocked `TM0` decider with one post-processing halt-state flip (`+1` step overhead). Directly solves endgame structural unit **`L-end-4`**.
   - `const_in_P`, `empty_in_P`, `univ_in_P`: scans input in `|x| + 1` steps and outputs a constant bit (`∅ ∈ P` and `Set.univ ∈ P`).

## Honest Boundary: Open Compiler Units (`L-end-7` & `L-end-9`)

In the frozen semantics (`PEqualBQP.Defs.UniformLanguages`), `Uniform` requires a literal single-tape Post Turing machine `TM0` over `{none, some false, some true}` running in `c * (n + 1)^k` steps and writing the exact unary-`field` serialization of the full polynomial-size unrolled `Program Nand n`. Completing:

- **`L-end-7` (`P ⊆ UniformNand`)** — compiling an arbitrary finite `TM0` transition table into `muxGates` / NAND layers, unrolling `T(n)` steps across the active tape window `[-T(n), T(n)]`, and certifying a polynomial-time `TM0` unary-input serializer; and
- **`L-end-9` (`UniformNand ⊆ P`)** — evaluating a serialized uniform fresh NAND family deterministically on `TM0`

remains intentionally open as high-value Season 1 research units eligible for direct proofs or `--kind cut` reductions.

## Season 1 Catalog Expansion (30 → 43 Units)

To match a multi-layer research tree without modifying any existing unit ID, statement, or frozen dependency, Wave 5 appends 13 Lean-4-typechecked units to `units/season-1.json`:

- **Foundations (`L-fnd-4..11`)**: `H² = I`, `X² = I`, `Z² = I`, `T² = S`, `S² = Z`, `HXH = Z`, `CNOT² = I`, and `CZ` wire symmetry.
- **Simulation (`L-sim-6`)**: Universal `StabRankLE (magicT n) (2 ^ n)` computational-basis bound.
- **Circuit synthesis (`L-deq-10`)**: Exact `tCount` additivity under concatenation (`C₁ ++ C₂`).
- **Endgame (`L-end-10..11`)**: Closure of `P` under intersection (`L₁ ⊓ L₂`) and union (`L₁ ⊔ L₂`).
- **Barriers / refutations (`L-bar-3`)**: Exact non-commutation of `H` and `T` on one qubit (`refute`).
