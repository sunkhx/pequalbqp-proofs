import Mathlib.Tactic.FinCases
import Mathlib.Tactic.NormNum
import Mathlib.Tactic.Ring
import PEqualBQP.Defs

namespace PEqualBQP.Outside.L_bar_3

open PEqualBQP

private def b0 : Bits 1 := fun _ => 0
private def b1 : Bits 1 := fun _ => 1

private lemma b0_ne_b1 : b0 ≠ b1 := by
  intro h
  have h0 := congrFun h 0
  simp [b0, b1] at h0

private lemma sum_bits1 (f : Bits 1 → ℂ) : ∑ z : Bits 1, f z = f b0 + f b1 := by
  rw [← Finset.sum_subset (Finset.subset_univ ({b0, b1} : Finset (Bits 1)))]
  · exact Finset.sum_pair b0_ne_b1
  · intro z _ hz
    exfalso
    apply hz
    simp only [Finset.mem_insert, Finset.mem_singleton]
    generalize h : z 0 = a
    fin_cases a
    · left; funext i; fin_cases i; exact h
    · right; funext i; fin_cases i; exact h

private lemma all_ne_zero (x y : Bits 1) : ∀ j : Fin 1, j ≠ 0 → x j = y j := by
  intro j hj
  fin_cases j
  exact absurd rfl hj

private lemma sqrt2_pos : (0 : ℝ) < Real.sqrt 2 :=
  Real.sqrt_pos.mpr (by norm_num)

private lemma omega_ne_one : omega ≠ 1 := by
  intro h
  have him := congrArg Complex.im h
  have hs : Real.sqrt 2 ≠ 0 := ne_of_gt sqrt2_pos
  have h1 : Complex.im omega = 1 / Real.sqrt 2 := by
    simp [omega, Complex.div_ofReal_im, one_div]
  rw [h1, Complex.one_im] at him
  exact (one_div_ne_zero hs) him

end PEqualBQP.Outside.L_bar_3

theorem PEqualBQP.Outside.L_bar_3 :
    ¬ ((PEqualBQP.Gate.H (0 : Fin 1)).mat * (PEqualBQP.Gate.T (0 : Fin 1)).mat =
       (PEqualBQP.Gate.T (0 : Fin 1)).mat * (PEqualBQP.Gate.H (0 : Fin 1)).mat) := by
  intro heq
  have hent := congrFun (congrFun heq PEqualBQP.Outside.L_bar_3.b0) PEqualBQP.Outside.L_bar_3.b1
  simp only [Matrix.mul_apply, PEqualBQP.Outside.L_bar_3.sum_bits1, PEqualBQP.Gate.mat,
    PEqualBQP.onQubit, Matrix.of_apply, PEqualBQP.Outside.L_bar_3.all_ne_zero, ite_true,
    PEqualBQP.Outside.L_bar_3.b0, PEqualBQP.Outside.L_bar_3.b1,
    PEqualBQP.matH, PEqualBQP.matT, Matrix.cons_val_zero, Matrix.cons_val_one,
    Matrix.head_cons, mul_zero, zero_mul, zero_add, add_zero, one_mul] at hent
  have hs : (Real.sqrt 2 : ℂ) ≠ 0 :=
    Complex.ofReal_ne_zero.mpr (ne_of_gt PEqualBQP.Outside.L_bar_3.sqrt2_pos)
  have hinv : (1 / (Real.sqrt 2 : ℂ)) ≠ 0 := one_div_ne_zero hs
  have hom : PEqualBQP.omega = 1 := by
    apply mul_left_cancel₀ hinv
    simpa [mul_one] using hent
  exact PEqualBQP.Outside.L_bar_3.omega_ne_one hom
