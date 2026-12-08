import Mathlib.Tactic.FinCases
import PEqualBQP.Defs

namespace PEqualBQP.Outside.L_fnd_5

open PEqualBQP

private lemma sum_bits_eq_update {n : ℕ} (q : Fin n) (x : Bits n) (f : Bits n → ℂ)
    (hf : ∀ z, (¬ ∀ j, j ≠ q → z j = x j) → f z = 0) :
    ∑ z : Bits n, f z = f (Function.update x q 0) + f (Function.update x q 1) := by
  have hne : Function.update x q 0 ≠ Function.update x q 1 := by
    intro h
    have hq := congrFun h q
    simp at hq
  rw [← Finset.sum_subset (Finset.subset_univ ({Function.update x q 0, Function.update x q 1} : Finset (Bits n)))]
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

private lemma onQubit_mul {n : ℕ} (q : Fin n) (A B : Matrix (Fin 2) (Fin 2) ℂ) :
    onQubit q A * onQubit q B = onQubit q (A * B) := by
  ext x y
  rw [Matrix.mul_apply]
  by_cases hxy : ∀ j, j ≠ q → x j = y j
  · rw [sum_bits_eq_update q x]
    · simp only [onQubit, Matrix.of_apply, Matrix.mul_apply, Fin.sum_univ_two, Function.update_self]
      have h0x : ∀ j, j ≠ q → x j = Function.update x q 0 j := fun j hj => (Function.update_of_ne hj _ _).symm
      have h1x : ∀ j, j ≠ q → x j = Function.update x q 1 j := fun j hj => (Function.update_of_ne hj _ _).symm
      have h0y : ∀ j, j ≠ q → Function.update x q 0 j = y j := fun j hj => by rw [Function.update_of_ne hj]; exact hxy j hj
      have h1y : ∀ j, j ≠ q → Function.update x q 1 j = y j := fun j hj => by rw [Function.update_of_ne hj]; exact hxy j hj
      split_ifs <;> first | rfl | exact absurd hxy ‹_› | exact absurd h0x ‹_› | exact absurd h1x ‹_› | exact absurd h0y ‹_› | exact absurd h1y ‹_›
    · intro z hz
      simp only [onQubit, Matrix.of_apply]
      have : ¬ ∀ j, j ≠ q → x j = z j := fun h => hz fun j hj => (h j hj).symm
      simp [this]
  · simp only [onQubit, Matrix.of_apply, hxy, ite_false]
    apply Finset.sum_eq_zero
    intro z _
    by_cases hxz : ∀ j, j ≠ q → x j = z j
    · have hzy : ¬ ∀ j, j ≠ q → z j = y j := fun h => hxy fun j hj => (hxz j hj).trans (h j hj)
      simp [hzy]
    · simp [hxz]

private lemma matX_sq : matX * matX = 1 := by
  ext i j
  fin_cases i <;> fin_cases j <;> simp [matX, Matrix.mul_apply, Fin.sum_univ_two]

private lemma onQubit_one {n : ℕ} (q : Fin n) : onQubit q 1 = 1 := by
  ext x y
  simp only [onQubit, Matrix.of_apply, Matrix.one_apply]
  by_cases h : x = y
  · subst h; simp
  · by_cases hall : ∀ j, j ≠ q → x j = y j
    · have hq : x q ≠ y q := fun heq => h (funext fun j => if hj : j = q then hj ▸ heq else hall j hj)
      simp [h, hq]
    · simp [hall, h]

end PEqualBQP.Outside.L_fnd_5

theorem PEqualBQP.Outside.L_fnd_5 :
    ∀ (n : ℕ) (q : Fin n), (PEqualBQP.Gate.X q).mat * (PEqualBQP.Gate.X q).mat = 1 := by
  intro n q
  change PEqualBQP.onQubit q PEqualBQP.matX * PEqualBQP.onQubit q PEqualBQP.matX = 1
  rw [PEqualBQP.Outside.L_fnd_5.onQubit_mul, PEqualBQP.Outside.L_fnd_5.matX_sq,
    PEqualBQP.Outside.L_fnd_5.onQubit_one]
