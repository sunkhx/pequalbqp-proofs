import PEqualBQP.Defs.Circuits

/-!
# Target operators and phase oracles

* `ccz`: the three-qubit controlled-controlled-`Z`, `diag(1, …, 1, -1)` (the `-1` on `|111⟩`).
* `toffoli`: the three-qubit controlled-controlled-`X`, flipping qubit 2 when qubits 0 and 1
  are both 1.
* `phaseOracle f`: the query `|x⟩ ↦ (-1)^{f x} |x⟩` to a Boolean function `f`.
* `OCircuit n`: a circuit that may also query an oracle: `some g` is the gate `g`, `none` is
  one query. `OCircuit.mat f C` is its operator when the oracle is `f`, and
  `OCircuit.queries C` the number of queries.
* `dot s x`: the inner product mod 2 of two bit strings (as a Boolean).
-/

namespace PEqualBQP

/-- The three-qubit `CCZ`: `-1` on `|111⟩`, `1` on every other basis string. -/
def ccz : Op 3 := Matrix.diagonal fun x => if x = (fun _ => 1) then -1 else 1

/-- The three-qubit Toffoli: flips qubit 2 when qubits 0 and 1 are both 1. -/
def toffoli : Op 3 :=
  Matrix.of fun x y =>
    if x 0 = 1 ∧ x 1 = 1 then (if y = Function.update x 2 (1 - x 2) then 1 else 0)
    else (if y = x then 1 else 0)

/-- The phase oracle of `f`: `|x⟩ ↦ (-1)^{f x} |x⟩`. -/
def phaseOracle {n : ℕ} (f : Bits n → Bool) : Op n :=
  Matrix.diagonal fun x => if f x then -1 else 1

/-- A circuit with oracle queries: `some g` is a gate, `none` is one query. Head acts first. -/
abbrev OCircuit (n : ℕ) := List (Option (Gate n))

/-- The operator of an oracle circuit when the oracle is `f`. -/
noncomputable def OCircuit.mat {n : ℕ} (f : Bits n → Bool) (C : OCircuit n) : Op n :=
  C.foldl (fun U o => (match o with | some g => g.mat | none => phaseOracle f) * U) 1

/-- The number of oracle queries of an oracle circuit. -/
def OCircuit.queries {n : ℕ} (C : OCircuit n) : ℕ := C.count none

/-- The inner product mod 2 of two bit strings, as a Boolean. -/
def dot {n : ℕ} (s x : Bits n) : Bool := decide ((∑ q, (s q : ℕ) * (x q : ℕ)) % 2 = 1)

end PEqualBQP
