import PEqualBQP.Defs.Circuits

/-!
# Stabilizer states, stabilizer rank and the magic state `|T⟩^{⊗n}`

* `IsStabilizerState v`: `v` is the output of a Clifford circuit on `|0…0⟩`. The gates
  `H, S, CNOT` generate the Clifford group (with its global phases), so these are exactly the
  `n`-qubit stabilizer states, each with every global phase that is a power of `ω`.
* `StabRankLE v k`: `v` is a complex linear combination of at most `k` stabilizer states
  (exactly `k` terms, any of whose coefficients may be `0`).
* `stabilizerRank v`: the least such `k` (`0` for the zero vector).
* `magicT n`: the state `|T⟩^{⊗n}`, `|T⟩ = (|0⟩ + ω|1⟩)/√2`. Its amplitude on `x` is
  `ω ^ weight x / (√2) ^ n`.

Why it matters: a Clifford+T circuit with `t` gates `T` can be simulated classically in time
about `stabilizerRank (magicT t)` times a polynomial (Bravyi, Smith, Smolin 2016; Bravyi, Gosset
2016). Bravyi, Smith and Smolin give a decomposition of `|T⟩^{⊗6}` into 7 stabilizer states.
These definitions claim nothing: the posted units say exactly what is asked.
-/

namespace PEqualBQP

/-- `v` is a stabilizer state: the output of a Clifford circuit on `|0…0⟩`. -/
def IsStabilizerState {n : ℕ} (v : Amp n) : Prop :=
  ∃ C : Circuit n, C.IsClifford ∧ v = C.out

/-- `v` is a linear combination of `k` stabilizer states. -/
def StabRankLE {n : ℕ} (v : Amp n) (k : ℕ) : Prop :=
  ∃ (c : Fin k → ℂ) (φ : Fin k → Amp n), (∀ j, IsStabilizerState (φ j)) ∧ v = ∑ j, c j • φ j

/-- The stabilizer rank: the least `k` with `StabRankLE v k`. -/
noncomputable def stabilizerRank {n : ℕ} (v : Amp n) : ℕ := sInf {k | StabRankLE v k}

/-- The magic state `|T⟩^{⊗n}`: amplitude `ω ^ weight x / (√2) ^ n` on `x`. -/
noncomputable def magicT (n : ℕ) : Amp n :=
  fun x => omega ^ weight x / (Real.sqrt 2 : ℂ) ^ n

end PEqualBQP
