import Mathlib.Data.Complex.Basic
import Mathlib.Analysis.SpecialFunctions.Pow.Real
import Mathlib.LinearAlgebra.Matrix.Notation
import Mathlib.LinearAlgebra.UnitaryGroup
import Mathlib.Data.Matrix.Basic
import Mathlib.Algebra.BigOperators.Fin

/-!
# Qubits, gates and circuits

The definitions every statement about circuits is read against. Nothing here is a claim: these
are words, frozen for the season. A statement may only speak of Mathlib and of the definitions
root (`PEqualBQP.Defs` and the modules under it).

* `Bits n`: the computational basis of `n` qubits, the bit strings `Fin n → Fin 2`. Qubit `q`
  of the basis string `x` is `x q`.
* `Amp n`: a vector of complex amplitudes, one per basis string. Not necessarily normalized.
* `Op n`: an operator on `n` qubits, a complex matrix indexed by basis strings.
* `omega`: `ω = (1 + i) / √2 = e^{iπ/4}`.
* `Gate n`: the gates `H S Sdg T Tdg X Z` on one qubit and `CNOT CZ` on two.
  `Gate.mat` is its matrix. `T` and `Tdg` are the only non-Clifford gates (`Gate.isT`).
* `Circuit n`: a list of gates, applied in list order (the head of the list acts first).
  `Circuit.mat` is the product, `Circuit.tCount` counts `T` and `Tdg`, `Circuit.out` is the
  output on `|0…0⟩`.

The matrices are the textbook ones (Nielsen and Chuang, section 4.2):
`H = 1/√2 [[1, 1], [1, -1]]`, `S = diag(1, i)`, `T = diag(1, ω)`, `X = [[0, 1], [1, 0]]`,
`Z = diag(1, -1)`; `CNOT c t` flips qubit `t` when qubit `c` is 1; `CZ c t` multiplies by `-1`
when both are 1. A two-qubit gate whose two qubits are the same qubit is the identity.
-/

namespace PEqualBQP

open Complex Matrix

/-- The computational basis of `n` qubits: bit strings. Qubit `q` of `x` is `x q`. -/
abbrev Bits (n : ℕ) := Fin n → Fin 2

/-- A vector of complex amplitudes over the computational basis of `n` qubits. -/
abbrev Amp (n : ℕ) := Bits n → ℂ

/-- An operator on `n` qubits: a complex matrix indexed by basis strings. -/
abbrev Op (n : ℕ) := Matrix (Bits n) (Bits n) ℂ

/-- `ω = (1 + i) / √2`, the primitive eighth root of unity `e^{iπ/4}`. -/
noncomputable def omega : ℂ := (1 + Complex.I) / (Real.sqrt 2 : ℂ)

/-- The Hamming weight of a basis string: the number of qubits set to 1. -/
def weight {n : ℕ} (x : Bits n) : ℕ := ∑ q, (x q : ℕ)

/-- The all-zero basis vector `|0…0⟩`. -/
def ket0 (n : ℕ) : Amp n := fun x => if x = 0 then 1 else 0

/-- The basis vector `|x⟩`. -/
def ket {n : ℕ} (x : Bits n) : Amp n := fun y => if y = x then 1 else 0

/-! ## One-qubit matrices -/

/-- Hadamard. -/
noncomputable def matH : Matrix (Fin 2) (Fin 2) ℂ :=
  !![1 / (Real.sqrt 2 : ℂ), 1 / (Real.sqrt 2 : ℂ); 1 / (Real.sqrt 2 : ℂ), -1 / (Real.sqrt 2 : ℂ)]

/-- Phase gate `S = diag(1, i)`. -/
def matS : Matrix (Fin 2) (Fin 2) ℂ := !![1, 0; 0, Complex.I]

/-- `S† = diag(1, -i)`. -/
def matSdg : Matrix (Fin 2) (Fin 2) ℂ := !![1, 0; 0, -Complex.I]

/-- `T = diag(1, ω)`. -/
noncomputable def matT : Matrix (Fin 2) (Fin 2) ℂ := !![1, 0; 0, omega]

/-- `T† = diag(1, conj ω)`. -/
noncomputable def matTdg : Matrix (Fin 2) (Fin 2) ℂ := !![1, 0; 0, star omega]

/-- Pauli `X`. -/
def matX : Matrix (Fin 2) (Fin 2) ℂ := !![0, 1; 1, 0]

/-- Pauli `Z`. -/
def matZ : Matrix (Fin 2) (Fin 2) ℂ := !![1, 0; 0, -1]

/-! ## Lifting to `n` qubits -/

/-- The one-qubit matrix `g` applied to qubit `q`, the identity on every other qubit. -/
def onQubit {n : ℕ} (q : Fin n) (g : Matrix (Fin 2) (Fin 2) ℂ) : Op n :=
  Matrix.of fun x y => if ∀ j, j ≠ q → x j = y j then g (x q) (y q) else 0

/-- The one-qubit matrix `g` applied to qubit `t` when qubit `c` is 1, the identity otherwise.
When `c = t` it is the identity. -/
def controlled {n : ℕ} (c t : Fin n) (g : Matrix (Fin 2) (Fin 2) ℂ) : Op n :=
  Matrix.of fun x y =>
    if c = t then (if x = y then 1 else 0)
    else if x c = 0 then (if x = y then 1 else 0)
    else if ∀ j, j ≠ t → x j = y j then g (x t) (y t) else 0

/-! ## Gates and circuits -/

/-- The gate set: Clifford gates `H S Sdg X Z CNOT CZ` and the non-Clifford `T Tdg`. -/
inductive Gate (n : ℕ) where
  | H (q : Fin n)
  | S (q : Fin n)
  | Sdg (q : Fin n)
  | T (q : Fin n)
  | Tdg (q : Fin n)
  | X (q : Fin n)
  | Z (q : Fin n)
  | CNOT (c t : Fin n)
  | CZ (c t : Fin n)
  deriving DecidableEq

/-- The matrix of a gate on `n` qubits. -/
noncomputable def Gate.mat {n : ℕ} : Gate n → Op n
  | .H q => onQubit q matH
  | .S q => onQubit q matS
  | .Sdg q => onQubit q matSdg
  | .T q => onQubit q matT
  | .Tdg q => onQubit q matTdg
  | .X q => onQubit q matX
  | .Z q => onQubit q matZ
  | .CNOT c t => controlled c t matX
  | .CZ c t => controlled c t matZ

/-- Is the gate `T` or `T†` (the non-Clifford gates)? -/
def Gate.isT {n : ℕ} : Gate n → Bool
  | .T _ => true
  | .Tdg _ => true
  | _ => false

/-- A circuit: a list of gates, the head acting first. -/
abbrev Circuit (n : ℕ) := List (Gate n)

/-- The operator of a circuit. The head of the list acts first: `[g₁, g₂]` is `g₂ * g₁`. -/
noncomputable def Circuit.mat {n : ℕ} (C : Circuit n) : Op n :=
  C.foldl (fun U g => g.mat * U) 1

/-- The number of `T` and `T†` gates of a circuit. -/
def Circuit.tCount {n : ℕ} (C : Circuit n) : ℕ := C.countP Gate.isT

/-- A Clifford circuit: no `T` and no `T†`. -/
def Circuit.IsClifford {n : ℕ} (C : Circuit n) : Prop := ∀ g ∈ C, g.isT = false

/-- The output of a circuit on `|0…0⟩`. -/
noncomputable def Circuit.out {n : ℕ} (C : Circuit n) : Amp n := (C.mat).mulVec (ket0 n)

end PEqualBQP
