import PEqualBQP.Defs

theorem PEqualBQP.Outside.L_deq_10 :
    ∀ (n : ℕ) (C₁ C₂ : PEqualBQP.Circuit n),
      PEqualBQP.Circuit.tCount (C₁ ++ C₂) =
        PEqualBQP.Circuit.tCount C₁ + PEqualBQP.Circuit.tCount C₂ := by
  intro n C₁ C₂
  unfold PEqualBQP.Circuit.tCount
  exact List.countP_append
