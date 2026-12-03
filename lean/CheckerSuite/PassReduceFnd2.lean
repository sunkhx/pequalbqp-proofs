import PEqualBQP.Defs

theorem CheckerSuite.PassReduceFnd2 :
    (∀ (n : ℕ) (g : PEqualBQP.Gate n), PEqualBQP.Gate.mat g ∈ Matrix.unitaryGroup (PEqualBQP.Bits n) ℂ) →
    (∀ (n : ℕ) (U : PEqualBQP.Op n) (C : PEqualBQP.Circuit n),
      U ∈ Matrix.unitaryGroup (PEqualBQP.Bits n) ℂ →
      (∀ g ∈ C, PEqualBQP.Gate.mat g ∈ Matrix.unitaryGroup (PEqualBQP.Bits n) ℂ) →
      C.foldl (fun V g => PEqualBQP.Gate.mat g * V) U ∈ Matrix.unitaryGroup (PEqualBQP.Bits n) ℂ) →
    ∀ (n : ℕ) (C : PEqualBQP.Circuit n), PEqualBQP.Circuit.mat C ∈ Matrix.unitaryGroup (PEqualBQP.Bits n) ℂ := by
  intro h1 h2 n C
  exact h2 n 1 C (one_mem _) (fun g _ => h1 n g)
