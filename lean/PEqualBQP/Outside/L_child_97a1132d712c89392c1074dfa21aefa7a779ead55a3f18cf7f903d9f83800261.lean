import PEqualBQP.Defs

namespace PEqualBQP.Outside.L_child_97a1132d712c89392c1074dfa21aefa7a779ead55a3f18cf7f903d9f83800261

open PEqualBQP

private theorem main_proof :
    ∀ (x1 : ℕ) (x2 : PEqualBQP.Amp x1),
      (∀ (x3 : PEqualBQP.Bits x1), PEqualBQP.IsStabilizerState (PEqualBQP.ket x3)) →
      PEqualBQP.StabRankLE x2 ((2 : ℕ) ^ x1) := by
  intro n v hstab
  have hcard : Fintype.card (Bits n) = 2 ^ n := by simp [Bits]
  let e : Fin (2 ^ n) ≃ Bits n := (Fintype.equivFinOfCardEq hcard).symm
  refine ⟨fun j => v (e j), fun j => ket (e j), fun j => hstab (e j), ?_⟩
  funext y
  rw [Finset.sum_apply]
  change v y = ∑ j : Fin (2 ^ n), v (e j) * ket (e j) y
  rw [Equiv.sum_comp e (fun x : Bits n => v x * ket x y)]
  rw [Finset.sum_eq_single y]
  · simp [ket]
  · intro x _ hx
    simp [ket, Ne.symm hx]
  · intro h
    exact absurd (Finset.mem_univ y) h

end PEqualBQP.Outside.L_child_97a1132d712c89392c1074dfa21aefa7a779ead55a3f18cf7f903d9f83800261

theorem PEqualBQP.Outside.L_child_97a1132d712c89392c1074dfa21aefa7a779ead55a3f18cf7f903d9f83800261 :
    ∀ (x1 : ℕ) (x2 : PEqualBQP.Amp x1),
      (∀ (x3 : PEqualBQP.Bits x1), PEqualBQP.IsStabilizerState (PEqualBQP.ket x3)) →
      PEqualBQP.StabRankLE x2 ((2 : ℕ) ^ x1) :=
  PEqualBQP.Outside.L_child_97a1132d712c89392c1074dfa21aefa7a779ead55a3f18cf7f903d9f83800261.main_proof
