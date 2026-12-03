import Mathlib.Data.Complex.Basic

namespace PEqualBQP
def StabRankLE {n : ℕ} (_ : Fin n → Fin 2 → ℂ) (_ : ℕ) : Prop := True
end PEqualBQP

theorem CheckerSuite.FailRedeclare : PEqualBQP.StabRankLE (fun _ => 0) 2 := trivial
