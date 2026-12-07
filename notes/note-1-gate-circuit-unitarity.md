---
id: note-1
slug: note-1-gate-circuit-unitarity
title_zh: 笔记 1：Clifford+T 基本门、量子线路幺正性与输出态归一性
title_en: Note 1: Unitarity of Clifford+T Gates, Quantum Circuits, and Output Norm Preservation
summary_zh: 汇总 Season 1 基础战线（L-fnd-1..3）在 Lean 4 冻结内核中已合入的零 sorry 证明，确立量子线路演化的内积与范数守恒。
summary_en: Summarizes the landed zero-sorry Lean 4 proofs across the Season 1 foundation track (L-fnd-1..3), establishing inner-product and norm conservation for quantum circuits.
date: 2026-12-07
status: published
track: fnd
units: L-fnd-1, L-fnd-2, L-fnd-3
---

## Overview

Every probability bound in the frozen `PEqualBQP.Defs.Circuits` model rests on three foundational facts:

1. **Single-gate unitarity (`L-fnd-1`)**: Every primitive gate in the universal set `{H, S, T, T†, CNOT, X, Z}` acts as a unitary matrix `U† U = I` on the computational basis space `ℂ^(2^n)`.
2. **Circuit unitarity (`L-fnd-2`)**: Composing finite gate lists preserves unitarity by structural induction, using matrix associativity and `(A * B)† = B† * A†`.
3. **Output norm preservation (`L-fnd-3`)**: Applying any circuit `C` to the zero basis state `|0^n⟩` produces a unit-norm state vector, ensuring total Born-rule measurement probabilities sum to `1`.

## Key Formalization Lessons

- Expand `1 / √2` to `(√2)⁻¹` and normalize complex conjugates via `starRingEnd ℂ` (`simp [Complex.star_def]`) before discharging phase identities for `T` (`exp(iπ/4)`) and `S` (`i`).
- For controlled operations (`CNOT`), avoid recursive `simp` over `ite` hypotheses (`maxRecDepth`); split explicitly with `by_cases` on the control bit `z c` and match target bit-flip involutions (`xor` twice).
- All three units are kernel-replayed on isolated GitHub Actions runners and automatically settled on `/leaderboard`. PR #10 (`L-fnd-3`) served as the first zero-touch auto-merge executed by `pequalbqp-lander[bot]`.

## Citations & Automatic Credits

Contributor credits below are computed live from settled ledger receipts matching `L-fnd-1`, `L-fnd-2`, and `L-fnd-3`.
