import Mathlib.Tactic.FinCases
import Mathlib.Tactic.Ring
import Mathlib.Tactic.NormNum
import PEqualBQP.Defs

/-
L-fnd-9 draft. The three general helpers are reused from L_fnd_7.
-/

namespace PEqualBQP.Outside.L_fnd_9

open PEqualBQP

private lemma sqrt2_sq : (Real.sqrt 2 : ℂ) ^ 2 = 2 := by
  rw [← Complex.ofReal_pow, Real.sq_sqrt (by norm_num : (0 : ℝ) ≤ 2)]
  norm_num

private lemma hx_core (a : ℂ) (h : a * a = 1 / 2) :
    (!![a, a; a, -a] : Matrix (Fin 2) (Fin 2) ℂ) *
      matX * !![a, a; a, -a] = matZ := by
  ext i j
  fin_cases i <;> fin_cases j <;>
    simp [matX, matZ, Matrix.mul_apply, Fin.sum_univ_two,
      neg_mul, mul_neg, h] <;> norm_num

private lemma matH_mul_X_mul_H : matH * matX * matH = matZ := by
  have hs : (Real.sqrt 2 : ℂ) * (Real.sqrt 2 : ℂ) = 2 := by
    simpa only [pow_two] using sqrt2_sq
  let a : ℂ := 1 / (Real.sqrt 2 : ℂ)
  have h : a * a = 1 / 2 := by
    dsimp only [a]
    rw [div_mul_div_comm, hs, one_mul]
  have hh : matH = !![a, a; a, -a] := by
    unfold matH
    rw [neg_div]
  rw [hh]
  exact hx_core a h

private lemma sum_bits_eq_update {n : ℕ} (q : Fin n) (x : Bits n)
    (f : Bits n → ℂ)
    (hf : ∀ z, (¬ ∀ j, j ≠ q → z j = x j) → f z = 0) :
    ∑ z : Bits n, f z =
      f (Function.update x q 0) + f (Function.update x q 1) := by
  have hne : Function.update x q 0 ≠ Function.update x q 1 := by
    intro h
    have hq := congrFun h q
    simp at hq
  rw [← Finset.sum_subset (Finset.subset_univ
    ({Function.update x q 0, Function.update x q 1} : Finset (Bits n)))]
  · rw [Finset.sum_pair hne]
  · intro z _ hz
    apply hf
    intro hall
    apply hz
    simp only [Finset.mem_insert, Finset.mem_singleton]
    generalize hzq : z q = a
    fin_cases a
    · left
      funext j
      by_cases hj : j = q
      · subst hj; simpa using hzq
      · rw [Function.update_of_ne hj]; exact hall j hj
    · right
      funext j
      by_cases hj : j = q
      · subst hj; simpa using hzq
      · rw [Function.update_of_ne hj]; exact hall j hj

private lemma onQubit_mul {n : ℕ} (q : Fin n)
    (A B : Matrix (Fin 2) (Fin 2) ℂ) :
    onQubit q A * onQubit q B = onQubit q (A * B) := by
  ext x y
  rw [Matrix.mul_apply]
  by_cases hxy : ∀ j, j ≠ q → x j = y j
  · rw [sum_bits_eq_update q x]
    · simp only [onQubit, Matrix.of_apply, Matrix.mul_apply,
        Fin.sum_univ_two, Function.update_self]
      have h0x : ∀ j, j ≠ q → x j = Function.update x q 0 j :=
        fun j hj => (Function.update_of_ne hj _ _).symm
      have h1x : ∀ j, j ≠ q → x j = Function.update x q 1 j :=
        fun j hj => (Function.update_of_ne hj _ _).symm
      have h0y : ∀ j, j ≠ q → Function.update x q 0 j = y j := by
        intro j hj
        rw [Function.update_of_ne hj]
        exact hxy j hj
      have h1y : ∀ j, j ≠ q → Function.update x q 1 j = y j := by
        intro j hj
        rw [Function.update_of_ne hj]
        exact hxy j hj
      simp only [if_pos hxy, if_pos h0x, if_pos h1x, if_pos h0y, if_pos h1y]
    · intro z hz
      simp only [onQubit, Matrix.of_apply]
      have : ¬ ∀ j, j ≠ q → x j = z j :=
        fun h => hz fun j hj => (h j hj).symm
      simp [this]
  · simp only [onQubit, Matrix.of_apply, hxy, ite_false]
    apply Finset.sum_eq_zero
    intro z _
    by_cases hxz : ∀ j, j ≠ q → x j = z j
    · have hzy : ¬ ∀ j, j ≠ q → z j = y j :=
        fun h => hxy fun j hj => (hxz j hj).trans (h j hj)
      simp [hzy]
    · simp [hxz]

end PEqualBQP.Outside.L_fnd_9

theorem PEqualBQP.Outside.L_fnd_9 :
    ∀ (n : ℕ) (q : Fin n),
      (PEqualBQP.Gate.H q).mat * (PEqualBQP.Gate.X q).mat *
        (PEqualBQP.Gate.H q).mat = (PEqualBQP.Gate.Z q).mat := by
  intro n q
  change PEqualBQP.onQubit q PEqualBQP.matH *
      PEqualBQP.onQubit q PEqualBQP.matX *
      PEqualBQP.onQubit q PEqualBQP.matH =
    PEqualBQP.onQubit q PEqualBQP.matZ
  rw [PEqualBQP.Outside.L_fnd_9.onQubit_mul,
    PEqualBQP.Outside.L_fnd_9.onQubit_mul,
    PEqualBQP.Outside.L_fnd_9.matH_mul_X_mul_H]
