# Unitary Matrix Normalization in Lean 4

Patterns validated while proving `L-fnd-1`, `L-fnd-2`, and `L-fnd-3` against the frozen `PEqualBQP.Defs.Circuits` kernel:

1. **Avoid division syntax mismatches**: Mathlib's `simp` rewrites `1 / Real.sqrt 2` into `(Real.sqrt 2)⁻¹`; normalize statements early with `field_simp` or `ring_nf`.
2. **Complex conjugate simplification**: Prefer `starRingEnd ℂ` (`simp [Complex.star_def, Matrix.conjTranspose_apply]`) over `star` when dealing with `T` phase roots `ω = (1 + I) / √2`.
3. **Prevent `maxRecDepth` loops on controlled gates**: Do not pass raw `ite` equalities straight into `simp [h]`. Split the control qubit explicitly with `by_cases hc : z q = true` and simplify each branch once.
4. **Finite basis sums**: Collapse `Finset.sum` over single-bit basis flips via `Finset.sum_eq_single` instead of expanding `2^n` terms.
5. **Respect proof file hygiene**: Run `pbqp tidy UNIT` to strip comments before final `pbqp check UNIT` (no `sorry`, `admit`, custom axioms, string literals, or meta code).
