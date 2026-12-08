import Mathlib.Tactic.FinCases
import PEqualBQP.Defs

namespace PEqualBQP.Outside.L_child_0e0ce8f3a922fbda385f79eb5db19f9675bc402408f4b7c91e55e1f61cd4b820

open PEqualBQP

private def flipBit {n : ℕ} (q : Fin n) (x : Bits n) : Bits n :=
  Function.update x q (1 - x q)

private lemma onQubit_matX_apply {n : ℕ} (q : Fin n) (x y : Bits n) :
    onQubit q matX x y = if x = flipBit q y then 1 else 0 := by
  simp only [onQubit, Matrix.of_apply]
  by_cases hx : x = flipBit q y
  · subst hx
    have hall : ∀ j, j ≠ q → flipBit q y j = y j := fun j hj => by
      simp [flipBit, Function.update_of_ne hj]
    rw [if_pos hall, if_pos rfl]
    simp only [flipBit, Function.update_self]
    generalize y q = a
    fin_cases a <;> simp [matX]
  · rw [if_neg hx]
    split_ifs with hall
    · have hneq : x q ≠ 1 - y q := by
        intro heq
        apply hx
        funext j
        by_cases hj : j = q
        · subst hj; simpa [flipBit] using heq
        · simp [flipBit, Function.update_of_ne hj, hall j hj]
      generalize x q = a at hneq ⊢
      generalize y q = b at hneq ⊢
      fin_cases a <;> fin_cases b <;> simp_all [matX]
    · rfl

private lemma mulVec_X_ket {n : ℕ} (q : Fin n) (y : Bits n) :
    (Gate.X q).mat.mulVec (ket y) = ket (flipBit q y) := by
  funext z
  change ∑ w : Bits n, onQubit q matX z w * ket y w = ket (flipBit q y) z
  rw [Finset.sum_eq_single y]
  · rw [onQubit_matX_apply]
    simp [ket]
  · intro w _ hw
    simp [ket, hw]
  · intro h
    exact absurd (Finset.mem_univ y) h

private lemma ket_zero_eq_ket0 (n : ℕ) : ket (0 : Bits n) = ket0 n := rfl

private def xList {n : ℕ} (x : Bits n) : List (Fin n) → Circuit n
  | [] => []
  | q :: qs => if x q = 1 then Gate.X q :: xList x qs else xList x qs

private lemma xList_clifford {n : ℕ} (x : Bits n) (l : List (Fin n)) :
    (xList x l).IsClifford := by
  induction l with
  | nil => intro g hg; cases hg
  | cons q qs ih =>
    intro g hg
    unfold xList at hg
    split_ifs at hg
    · rcases List.mem_cons.mp hg with rfl | hmem
      · rfl
      · exact ih g hmem
    · exact ih g hg

private lemma foldl_mulVec_ket {n : ℕ} (x : Bits n) (l : List (Fin n)) (U : Op n) (y : Bits n)
    (hU : U.mulVec (ket0 n) = ket y) :
    (l.foldl (fun A q => if x q = 1 then (Gate.X q).mat * A else A) U).mulVec (ket0 n) =
      ket (l.foldl (fun w q => if x q = 1 then flipBit q w else w) y) := by
  induction l generalizing U y with
  | nil => exact hU
  | cons q qs ih =>
    simp only [List.foldl_cons]
    split_ifs with hq
    · apply ih
      rw [← Matrix.mulVec_mulVec, hU, mulVec_X_ket]
    · exact ih U y hU

private lemma foldl_xList_eq {n : ℕ} (x : Bits n) (l : List (Fin n)) (U : Op n) :
    (xList x l).foldl (fun A g => g.mat * A) U =
      l.foldl (fun A q => if x q = 1 then (Gate.X q).mat * A else A) U := by
  induction l generalizing U with
  | nil => rfl
  | cons q qs ih =>
    simp only [xList, List.foldl_cons]
    by_cases hq : x q = 1
    · rw [if_pos hq, if_pos hq, List.foldl_cons]
      exact ih _
    · rw [if_neg hq, if_neg hq]
      exact ih _

private lemma foldl_flip_apply {n : ℕ} (x : Bits n) (l : List (Fin n)) (hl : l.Nodup)
    (y : Bits n) (j : Fin n) :
    (l.foldl (fun w q => if x q = 1 then flipBit q w else w) y) j =
      if j ∈ l ∧ x j = 1 then 1 - y j else y j := by
  induction l generalizing y with
  | nil => simp
  | cons q qs ih =>
    rw [List.nodup_cons] at hl
    simp only [List.foldl_cons]
    rw [ih hl.2]
    by_cases hjq : j = q
    · subst hjq
      have hnot : ¬ (j ∈ qs ∧ x j = 1) := fun h => hl.1 h.1
      rw [if_neg hnot]
      by_cases hxj : x j = 1
      · rw [if_pos hxj, if_pos ⟨List.mem_cons_self, hxj⟩]
        simp [flipBit]
      · rw [if_neg hxj, if_neg (fun h => hxj h.2)]
    · have hmem : (j ∈ q :: qs ∧ x j = 1) ↔ (j ∈ qs ∧ x j = 1) := by
        simp [List.mem_cons, hjq]
      have hval : (if x q = 1 then flipBit q y else y) j = y j := by
        by_cases hxq : x q = 1
        · rw [if_pos hxq]; simp [flipBit, Function.update_of_ne hjq]
        · rw [if_neg hxq]
      simp only [hval, hmem]

private theorem main_proof :
    ∀ (x1 : ℕ) (x2 : PEqualBQP.Bits x1), PEqualBQP.IsStabilizerState (PEqualBQP.ket x2) := by
  intro n x
  refine ⟨xList x (List.finRange n), xList_clifford x (List.finRange n), ?_⟩
  unfold Circuit.out Circuit.mat
  rw [foldl_xList_eq, foldl_mulVec_ket x (List.finRange n) 1 0 (by simp [ket_zero_eq_ket0])]
  congr 1
  funext j
  rw [foldl_flip_apply x (List.finRange n) (List.nodup_finRange n) 0 j]
  have hmem : j ∈ List.finRange n := List.mem_finRange j
  generalize hx : x j = a
  fin_cases a
  · simp [hmem]
  · simp [hmem]

end PEqualBQP.Outside.L_child_0e0ce8f3a922fbda385f79eb5db19f9675bc402408f4b7c91e55e1f61cd4b820

theorem PEqualBQP.Outside.L_child_0e0ce8f3a922fbda385f79eb5db19f9675bc402408f4b7c91e55e1f61cd4b820 :
    ∀ (x1 : ℕ) (x2 : PEqualBQP.Bits x1), PEqualBQP.IsStabilizerState (PEqualBQP.ket x2) :=
  PEqualBQP.Outside.L_child_0e0ce8f3a922fbda385f79eb5db19f9675bc402408f4b7c91e55e1f61cd4b820.main_proof
