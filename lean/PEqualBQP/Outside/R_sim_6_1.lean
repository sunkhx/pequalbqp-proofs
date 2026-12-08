import PEqualBQP.Defs

theorem PEqualBQP.Outside.R_sim_6_1 :
    (∀ (n : ℕ) (x : PEqualBQP.Bits n), PEqualBQP.IsStabilizerState (PEqualBQP.ket x)) →
    (∀ (n : ℕ) (v : PEqualBQP.Amp n),
      (∀ x : PEqualBQP.Bits n, PEqualBQP.IsStabilizerState (PEqualBQP.ket x)) →
      PEqualBQP.StabRankLE v (2 ^ n)) →
    (∀ n : ℕ, PEqualBQP.StabRankLE (PEqualBQP.magicT n) (2 ^ n)) := by
  exact fun h1 h2 n => h2 n (PEqualBQP.magicT n) (h1 n)
