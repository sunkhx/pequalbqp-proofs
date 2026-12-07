# Proof Methods & Reusable Tactics (`methods/`)

This directory collects documented proof engineering recipes, tactic idioms, and search helpers useful across families of PEqualBQP units.

- [`unitary-simp.md`](unitary-simp.md) — Complex conjugate, phase, and `ite` normalization patterns for `PEqualBQP.Defs.Circuits`.
- [`find/README.md`](find/README.md) — Guidelines for deterministic search over `search` shard encodings (`[lo, hi)`) and producing reproducible `program_sha256` digests.
