import Mathlib.Tactic.FinCases
import Mathlib.Tactic.Ring
import Mathlib.Tactic.NormNum
import PEqualBQP.Defs

namespace CheckerSuite.PassSim1

open PEqualBQP

noncomputable def c1 : Circuit 2 := [.H 0, .CNOT 0 1, .S 1]
noncomputable def c2 : Circuit 2 := [.H 0, .CNOT 0 1, .X 1]

lemma c1_clifford : c1.IsClifford := by
  intro g hg
  simp only [c1, List.mem_cons, List.not_mem_nil, or_false] at hg
  rcases hg with rfl | rfl | rfl <;> rfl

lemma c2_clifford : c2.IsClifford := by
  intro g hg
  simp only [c2, List.mem_cons, List.not_mem_nil, or_false] at hg
  rcases hg with rfl | rfl | rfl <;> rfl

lemma sqrt2_sq : ((Real.sqrt 2 : ℂ) ^ 2) = 2 := by
  rw [← Complex.ofReal_pow, Real.sq_sqrt (by norm_num : (0 : ℝ) ≤ 2)]
  norm_num

lemma inv_sqrt2_mul_self : (1 / (Real.sqrt 2 : ℂ)) * (1 / (Real.sqrt 2 : ℂ)) = 1 / 2 := by
  have h : (Real.sqrt 2 : ℂ) ^ 2 = 2 := sqrt2_sq
  calc
    (1 / (Real.sqrt 2 : ℂ)) * (1 / (Real.sqrt 2 : ℂ))
        = 1 / ((Real.sqrt 2 : ℂ) ^ 2) := by ring
    _ = 1 / 2 := by rw [h]

lemma omega_sq : omega ^ 2 = Complex.I := by
  unfold omega
  rw [div_pow, sqrt2_sq]
  have h : (1 + Complex.I) ^ 2 = 2 * Complex.I := by
    ring_nf
    rw [Complex.I_sq]
    ring
  rw [h]
  ring

lemma bits2_eq (x : Bits 2) (a b : Fin 2) (h0 : x 0 = a) (h1 : x 1 = b) :
    x = ![a, b] := by
  funext i
  fin_cases i <;> simp [h0, h1]

lemma eq_of_bits2 (x : Bits 2) :
    x = ![0, 0] ∨ x = ![0, 1] ∨ x = ![1, 0] ∨ x = ![1, 1] := by
  have h0 : x 0 = 0 ∨ x 0 = 1 := by
    generalize x 0 = a
    fin_cases a <;> simp
  have h1 : x 1 = 0 ∨ x 1 = 1 := by
    generalize x 1 = b
    fin_cases b <;> simp
  rcases h0 with h0 | h0 <;> rcases h1 with h1 | h1
  · left; exact bits2_eq x 0 0 h0 h1
  · right; left; exact bits2_eq x 0 1 h0 h1
  · right; right; left; exact bits2_eq x 1 0 h0 h1
  · right; right; right; exact bits2_eq x 1 1 h0 h1

lemma sum_bits2 (f : Bits 2 → ℂ) :
    ∑ y : Bits 2, f y = f ![0, 0] + f ![0, 1] + f ![1, 0] + f ![1, 1] := by
  let e : Bits 2 ≃ Fin 2 × Fin 2 :=
    { toFun := fun x => (x 0, x 1)
      invFun := fun p => ![p.1, p.2]
      left_inv := fun x => by funext i; fin_cases i <;> rfl
      right_inv := fun p => by cases p; rfl }
  rw [Fintype.sum_equiv e f (fun p => f ![p.1, p.2])
        (fun x => congrArg f (bits2_eq x (x 0) (x 1) rfl rfl))]
  simp [Fintype.sum_prod_type, Fin.sum_univ_two, add_assoc]

lemma zero_eq_b00 : (0 : Bits 2) = ![0, 0] := by
  funext i; fin_cases i <;> rfl

lemma c1_out_eval (x : Bits 2) :
    c1.out x =
      if x = ![0, 0] then 1 / (Real.sqrt 2 : ℂ)
      else if x = ![1, 1] then Complex.I / (Real.sqrt 2 : ℂ)
      else 0 := by
  unfold c1 Circuit.out Circuit.mat
  simp only [List.foldl_cons, List.foldl_nil, mul_one]
  rcases eq_of_bits2 x with rfl | rfl | rfl | rfl <;>
    simp [Matrix.mulVec, dotProduct, Matrix.mul_apply, sum_bits2, Gate.mat, onQubit, controlled,
          matH, matS, matX, ket0, zero_eq_b00, Fin.forall_fin_two, div_eq_mul_inv]

lemma c2_out_eval (x : Bits 2) :
    c2.out x =
      if x = ![0, 1] then 1 / (Real.sqrt 2 : ℂ)
      else if x = ![1, 0] then 1 / (Real.sqrt 2 : ℂ)
      else 0 := by
  unfold c2 Circuit.out Circuit.mat
  simp only [List.foldl_cons, List.foldl_nil, mul_one]
  rcases eq_of_bits2 x with rfl | rfl | rfl | rfl <;>
    simp [Matrix.mulVec, dotProduct, Matrix.mul_apply, sum_bits2, Gate.mat, onQubit, controlled,
          matH, matX, ket0, zero_eq_b00, Fin.forall_fin_two]

end CheckerSuite.PassSim1

theorem CheckerSuite.PassSim1 : PEqualBQP.StabRankLE (PEqualBQP.magicT 2) 2 := by
  refine ⟨![1 / (Real.sqrt 2 : ℂ), PEqualBQP.omega / (Real.sqrt 2 : ℂ)],
          ![CheckerSuite.PassSim1.c1.out, CheckerSuite.PassSim1.c2.out], ?_, ?_⟩
  · intro j
    fin_cases j
    · exact ⟨CheckerSuite.PassSim1.c1, CheckerSuite.PassSim1.c1_clifford, rfl⟩
    · exact ⟨CheckerSuite.PassSim1.c2, CheckerSuite.PassSim1.c2_clifford, rfl⟩
  · funext x
    simp only [Fin.sum_univ_two, Finset.sum_apply, Pi.smul_apply, smul_eq_mul,
               Matrix.cons_val_zero, Matrix.cons_val_one,
               CheckerSuite.PassSim1.c1_out_eval, CheckerSuite.PassSim1.c2_out_eval]
    rcases CheckerSuite.PassSim1.eq_of_bits2 x with rfl | rfl | rfl | rfl
    all_goals
      simp [PEqualBQP.magicT, PEqualBQP.weight, Fin.sum_univ_two,
            CheckerSuite.PassSim1.omega_sq, CheckerSuite.PassSim1.sqrt2_sq]
      have h := CheckerSuite.PassSim1.inv_sqrt2_mul_self
      grind
