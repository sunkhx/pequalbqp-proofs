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

end CheckerSuite.PassSim1

theorem CheckerSuite.PassSim1 : PEqualBQP.StabRankLE (PEqualBQP.magicT 2) 2 := by
  refine ⟨![1 / (Real.sqrt 2 : ℂ), PEqualBQP.omega / (Real.sqrt 2 : ℂ)],
          ![CheckerSuite.PassSim1.c1.out, CheckerSuite.PassSim1.c2.out], ?_, ?_⟩
  · intro j
    fin_cases j
    · exact ⟨CheckerSuite.PassSim1.c1, CheckerSuite.PassSim1.c1_clifford, rfl⟩
    · exact ⟨CheckerSuite.PassSim1.c2, CheckerSuite.PassSim1.c2_clifford, rfl⟩
  · funext x
    have h0 := x 0
    have h1 := x 1
    fin_cases h0 <;> fin_cases h1
    all_goals
      have hx : x = ![_, _] := CheckerSuite.PassSim1.bits2_eq x _ _ ‹_› ‹_›
      subst hx
      simp [CheckerSuite.PassSim1.c1, CheckerSuite.PassSim1.c2,
            PEqualBQP.Circuit.out, PEqualBQP.Circuit.mat, PEqualBQP.Gate.mat,
            PEqualBQP.onQubit, PEqualBQP.controlled, PEqualBQP.matH, PEqualBQP.matS,
            PEqualBQP.matX, PEqualBQP.ket0, PEqualBQP.magicT, PEqualBQP.weight,
            Matrix.mulVec, dotProduct, Fin.sum_univ_two, Fintype.sum_pi_type,
            CheckerSuite.PassSim1.omega_sq, CheckerSuite.PassSim1.sqrt2_sq]
      try ring
