import Mathlib.Computability.Language
import Mathlib.Computability.TuringMachine.PostTuringMachine
import PEqualBQP.Defs.Circuits

/-!
# Uniform decision languages and reversible simulation of NAND networks

`P` uses Mathlib's deterministic single-tape Post machine `Turing.TM0`. `BQP` uses
length-uniform circuits with the finite gate alphabet H, T, CNOT and reversible NAND.
The first three operators come from the frozen circuit model. Reversible NAND adds
`1 - a*b` modulo two to a separate target. Its matrix entries are zero or one.
This fixed local gate is X composed with Toffoli (with equal controls, X composed
with CNOT). Width, gate count, generation time and the two error thresholds are explicit.

`uniformNand_subset_BQP` compiles a family of *irreversible*, fresh-target NAND
networks and proves exact measured answers for every input word, including the empty
word. Its remaining classical prerequisite for `P ⊆ BQP` is the construction of
polynomial-size, polynomial-time length-uniform NAND networks for arbitrary clocked
TM0 deciders. Such a construction has to compile the finite transition table, unroll
the bounded tape computation, and prove the running time of the description generator.
Equivalence between alternative universal gate sets is a separate synthesis theorem.

Library survey at the project pins: `Mathlib.Computability.Language` supplies `Language Bool`.
`Mathlib.Computability.TuringMachine.Computable` also has `TM2ComputableInPolyTime`;
its bundled `FinTM2` carries finiteness for the input stack alphabet. TM0 gives a literal
one-action clock and a single fixed three-symbol alphabet for the entire tape. Physlib's
`QuantumInfo.States.Pure.Qubit` supplies bundled H/T and controlled gates, and
`QuantumInfo.Measurements.POVM` supplies general finite measurements. Here a single
computational-basis marginal suffices. The local cache contains the project's frozen
`Bits`, `ket` and gate matrices; `QGate.mat_unitary` and `acceptance_mem_unitInterval`
certify them for this gate alphabet and measurement without a Physlib build.
-/

namespace PEqualBQP.UniformLanguages

abbrev Word := List Bool
abbrev DecisionLanguage := Language Bool

/-- One transition moves one square or writes one symbol. `none` is blank, so a
trailing zero input bit remains distinguishable from end of input. -/
abbrev Machine (s : ℕ) := Turing.TM0.Machine (Option Bool) (Fin (s + 1))

/-- After at most `t` transitions the machine must halt with exactly `out` from
its head to the right. Work to the left of the head may be discarded. -/
def OutputsWithin {s} (M : Machine s) (input out : Word) (t : ℕ) : Prop :=
  ∃ z, Nonempty (StateTransition.EvalsToInTime (Turing.TM0.step M)
      (Turing.TM0.init (input.map some)) (some z) t) ∧
    Turing.TM0.step M z = none ∧ z.Tape.right₀ = Turing.ListBlank.mk (out.map some)

/-- A single finite machine and polynomial bound serve all inputs in the indexed domain. -/
def PolyTransduces {ι : Type} (input out : ι → Word) : Prop :=
  ∃ (s : ℕ) (M : Machine s) (c k : ℕ), ∀ i,
    OutputsWithin M (input i) (out i) (c * ((input i).length + 1) ^ k)

def P : Set DecisionLanguage := {L | ∃ f : Word → Bool,
  PolyTransduces id (fun x => [f x]) ∧ ∀ x, x ∈ L ↔ f x = true}

/-- Prefix-free natural number field, including its zero terminator. -/
def field (n : ℕ) : Word := List.replicate n true ++ [false]

/-- The target differs from both controls. Repeating a control implements a negation
when the destination starts at zero. -/
structure Nand (w : ℕ) where
  a : Fin w
  b : Fin w
  dst : Fin w
  a_ne : a ≠ dst
  b_ne : b ≠ dst

namespace Nand

variable {w : ℕ} (g : Nand w)

def code : Word := field 0 ++ field g.a.val ++ field g.b.val ++ field g.dst.val

def value (x : Bits w) : Fin 2 := 1 - x g.a * x g.b

/-- Irreversible overwrite, even when the old destination is one. -/
def write (x : Bits w) : Bits w := Function.update x g.dst (g.value x)

/-- Reversible action on *every* basis string, including dirty work bits. -/
def toggle (x : Bits w) : Bits w := Function.update x g.dst (x g.dst + g.value x)

theorem toggle_involutive : Function.Involutive g.toggle := by
  intro x
  have cancel : ∀ d b : Fin 2, d + b + b = d := by decide
  funext i
  by_cases h : i = g.dst
  · subst i
    simp [toggle, value, g.a_ne, g.b_ne, cancel]
  · simp [toggle, h]

def perm : Equiv.Perm (Bits w) := g.toggle_involutive.toPerm _

/-- Basis action of a controlled-controlled bit flip followed by an unconditional bit flip.
With duplicate controls `a*b` is the single control bit. -/
theorem toggle_eq_not_after_ccx (x : Bits w) :
    let ccx := Function.update x g.dst (x g.dst + x g.a * x g.b)
    g.toggle x = Function.update ccx g.dst (1 - ccx g.dst) := by
  have truth : ∀ d a b : Fin 2, d + (1 - a * b) = 1 - (d + a * b) := by decide
  simp [toggle, value, truth]

theorem toggle_eq_write (x : Bits w) (clean : x g.dst = 0) : g.toggle x = g.write x := by
  simp [toggle, write, clean]

end Nand

/-- Fixed arity, no gate specified by an arbitrary unitary or a real parameter. -/
inductive QGate (w : ℕ) where
  | rnand (g : Nand w)
  | H (q : Fin w)
  | T (q : Fin w)
  | CNOT (c t : Fin w)

namespace QGate

variable {w : ℕ}

def code : QGate w → Word
  | .rnand g => g.code
  | .H q => field 1 ++ field q.val
  | .T q => field 2 ++ field q.val
  | .CNOT c t => field 3 ++ field c.val ++ field t.val

noncomputable def mat : QGate w → Op w
  | .rnand g => Matrix.of fun y x => ket (g.perm x) y
  | .H q => (Gate.H q).mat
  | .T q => (Gate.T q).mat
  | .CNOT c t => (Gate.CNOT c t).mat

/-- Matrix action on a single computational basis column. -/
theorem rnand_ket (g : Nand w) (x : Bits w) :
    (mat (.rnand g)).mulVec (ket x) = ket (g.toggle x) := by
  classical
  funext y
  simp [Matrix.mulVec, dotProduct, mat, ket, mul_ite, Nand.perm]
  split_ifs <;> simp_all

open scoped Kronecker

private theorem onQubit_unitary (q : Fin w) {U : Matrix (Fin 2) (Fin 2) ℂ}
    (hu : U ∈ unitary _) : onQubit q U ∈ unitary (Op w) := by
  classical
  let e := Equiv.funSplitAt q (Fin 2)
  let Irest : Matrix ({j // j ≠ q} → Fin 2) ({j // j ≠ q} → Fin 2) ℂ := 1
  have repr : onQubit q U = (U ⊗ₖ Irest).submatrix e e := by
    ext x y
    have he : (fun j : {j // j ≠ q} => x j.val) = (fun j : {j // j ≠ q} => y j.val) ↔ ∀ j, j ≠ q → x j = y j :=
      ⟨fun h j hj => congrFun h ⟨j, hj⟩, fun h => funext fun j => h j j.property⟩
    simp [onQubit, Matrix.kroneckerMap_apply, e, Irest, Matrix.one_apply, he, mul_ite]
  rw [repr, Matrix.submatrix_equiv_mem_unitary]
  exact Matrix.kronecker_mem_unitary hu (one_mem _)

private theorem matH_unitary : matH ∈ unitary _ := by
  rw [Matrix.mem_unitaryGroup_iff']
  have hs : (Real.sqrt 2 : ℂ) ^ 2 = 2 := by exact_mod_cast Real.sq_sqrt (by norm_num : (0 : ℝ) ≤ 2)
  have hn : (Real.sqrt 2 : ℂ) ≠ 0 := by exact_mod_cast (Real.sqrt_pos.2 (by norm_num : (0 : ℝ) < 2)).ne'
  ext i j
  fin_cases i <;> fin_cases j <;>
    simp [matH, Matrix.mul_apply, Fin.sum_univ_two, Matrix.star_eq_conjTranspose] <;>
    field_simp <;> ring_nf <;> simp [hs]

private theorem matT_unitary : matT ∈ unitary _ := by
  rw [Matrix.mem_unitaryGroup_iff']
  have hs : (Real.sqrt 2 : ℂ) ^ 2 = 2 := by exact_mod_cast Real.sq_sqrt (by norm_num : (0 : ℝ) ≤ 2)
  have hn : (Real.sqrt 2 : ℂ) ≠ 0 := by exact_mod_cast (Real.sqrt_pos.2 (by norm_num : (0 : ℝ) < 2)).ne'
  ext i j
  fin_cases i <;> fin_cases j <;>
    simp [matT, omega, Matrix.mul_apply, Fin.sum_univ_two, Matrix.star_eq_conjTranspose]
  field_simp
  linear_combination -hs - Complex.I_sq

/-- A basis permutation has orthonormal columns. -/
private theorem permutation_unitary (e : Equiv.Perm (Bits w)) :
    (Matrix.of fun y x => ket (e x) y) ∈ unitary (Op w) := by
  classical
  rw [Matrix.mem_unitaryGroup_iff']
  ext x y
  simp only [Matrix.mul_apply, Matrix.star_eq_conjTranspose, Matrix.conjTranspose_apply, Matrix.of_apply]
  rw [Finset.sum_eq_single (e x)]
  · by_cases h : x = y <;> simp [ket, Matrix.one_apply, h]
  · intro i _ hi
    simp [ket, hi]
  · simp

private def cx (c t : Fin w) (x : Bits w) : Bits w :=
  if c = t ∨ x c = 0 then x else Function.update x t (1 - x t)

private theorem cx_involutive (c t : Fin w) : Function.Involutive (cx c t) := by
  intro x
  by_cases h : c = t ∨ x c = 0
  · simp [cx, h]
  · obtain ⟨hc, hx⟩ := not_or.mp h
    funext i
    by_cases hi : i = t <;> simp [cx, hc, hx, hi]

private theorem cx_matrix (c t : Fin w) :
    (Gate.CNOT c t).mat = Matrix.of fun y x => ket ((cx_involutive c t).toPerm _ x) y := by
  ext y x
  change controlled c t matX y x = if y = cx c t x then 1 else 0
  have swap : (y = cx c t x) ↔ (x = cx c t y) :=
    ⟨fun h => by rw [h, cx_involutive], fun h => by rw [h, cx_involutive]⟩
  simp only [swap]
  by_cases h : c = t ∨ y c = 0
  · rcases h with hc | hz <;> simp [controlled, cx, *, eq_comm]
  · obtain ⟨hc, hz⟩ := not_or.mp h
    have bit : ∀ i j : Fin 2, matX i j = if j = 1 - i then 1 else 0 := by
      intro i j
      fin_cases i <;> fin_cases j <;> rfl
    have eq : x = Function.update y t (1 - y t) ↔
        (∀ j, j ≠ t → y j = x j) ∧ x t = 1 - y t := by
      constructor
      · rintro rfl
        exact ⟨fun j hj => (Function.update_of_ne hj ..).symm, by simp⟩
      · rintro ⟨off, atWire⟩
        funext j
        by_cases hj : j = t <;> simp [hj, atWire, off]
    simp [controlled, cx, hc, hz, eq, bit, ite_and]

/-- Every allowed instruction is unitary on the entire register. -/
theorem mat_unitary (g : QGate w) : g.mat ∈ unitary (Op w) := by
  cases g with
  | H q => exact onQubit_unitary q matH_unitary
  | T q => exact onQubit_unitary q matT_unitary
  | rnand g => exact permutation_unitary g.perm
  | CNOT c t => rw [mat, cx_matrix]; exact permutation_unitary _

end QGate

/-- Input bits occupy wires `[0,n)` in list order, followed by zero work bits. -/
def initial (x : Word) (k : ℕ) : Bits (x.length + k) := fun i =>
  if h : i.val < x.length then (if x[i.val] then 1 else 0) else 0

/-- Apply the head gate first. -/
noncomputable def runQ {w : ℕ} (gates : List (QGate w)) (ψ : Amp w) : Amp w :=
  gates.foldl (fun v g => g.mat.mulVec v) ψ

/-- The Born weight for measuring one on the designated wire, marginalizing all others. -/
noncomputable def probOne {w : ℕ} (q : Fin w) (ψ : Amp w) : ℝ :=
  ∑ y : Bits w, if y q = 1 then Complex.normSq (ψ y) else 0

theorem probOne_ket {w : ℕ} (q : Fin w) (x : Bits w) :
    probOne q (ket x) = if x q = 1 then 1 else 0 := by
  classical
  unfold probOne
  rw [Finset.sum_eq_single x]
  · simp [ket]
  · intro y _ hy
    simp [ket, hy]
  · simp

structure Program (G : ℕ → Type) (n : ℕ) where
  ancillas : ℕ
  output : Fin (n + ancillas)
  gates : List (G (n + ancillas))

/-- The description specifies all workspace and the output wire, including for empty circuits.
Gate arities give the remaining field boundaries. All fields have unary wire addresses. -/
def Program.code {G n} (C : Program G n) (encode : ∀ {w}, G w → Word) : Word :=
  field C.ancillas ++ field C.output.val ++ field C.gates.length ++ C.gates.flatMap encode

namespace Description

/-- Read a delimited field and return the unconsumed suffix. -/
def readField : Word → Option (ℕ × Word)
  | [] => none
  | false :: bs => some (0, bs)
  | true :: bs => do
      let (i, rest) ← readField bs
      return (i + 1, rest)

@[simp] theorem readField_append (i : ℕ) (rest : Word) :
    readField (field i ++ rest) = some (i, rest) := by
  induction i with
  | zero => rfl
  | succ i ih =>
    simp only [field, List.replicate_succ, List.cons_append, readField] at ih ⊢
    rw [ih]
    rfl

def wire (w : ℕ) (bs : Word) : Option (Fin w × Word) := do
  let (i, rest) ← readField bs
  if h : i < w then return (⟨i, h⟩, rest) else none

@[simp] theorem wire_append {w} (i : Fin w) (rest : Word) :
    wire w (field i.val ++ rest) = some (i, rest) := by simp [wire, i.isLt]

def gate (w : ℕ) (bs : Word) : Option (QGate w × Word) := do
  let (tag, rest) ← readField bs
  match tag with
  | 0 =>
    let (a, rest) ← wire w rest
    let (b, rest) ← wire w rest
    let (t, rest) ← wire w rest
    if h : a ≠ t ∧ b ≠ t then return (.rnand ⟨a, b, t, h.1, h.2⟩, rest) else none
  | 1 =>
    let (q, rest) ← wire w rest
    return (.H q, rest)
  | 2 =>
    let (q, rest) ← wire w rest
    return (.T q, rest)
  | 3 =>
    let (c, rest) ← wire w rest
    let (t, rest) ← wire w rest
    return (.CNOT c t, rest)
  | _ => none

@[simp] theorem gate_append {w} (g : QGate w) (rest : Word) :
    gate w (g.code ++ rest) = some (g, rest) := by
  cases g with
  | rnand g => simp [QGate.code, Nand.code, gate, List.append_assoc, g.a_ne, g.b_ne]
  | _ => simp [QGate.code, gate, List.append_assoc]

def gates (w : ℕ) : ℕ → Word → Option (List (QGate w) × Word)
  | 0, bs => some ([], bs)
  | n + 1, bs => do
    let (g, rest) ← gate w bs
    let (gs, rest) ← gates w n rest
    return (g :: gs, rest)

@[simp] theorem gates_append {w} (gs : List (QGate w)) (rest : Word) :
    gates w gs.length (gs.flatMap QGate.code ++ rest) = some (gs, rest) := by
  induction gs with
  | nil => rfl
  | cons g gs ih => simp [gates, List.append_assoc, ih]

def decode (n : ℕ) (bs : Word) : Option (Program QGate n) := do
  let (k, rest) ← readField bs
  let (q, rest) ← wire (n + k) rest
  let (count, rest) ← readField rest
  let (gs, []) ← gates (n + k) count rest | none
  return ⟨k, q, gs⟩

theorem decode_code {n} (C : Program QGate n) : decode n (C.code QGate.code) = some C := by
  have done := gates_append C.gates []
  simp only [List.append_nil] at done
  simp [decode, Program.code, List.append_assoc, done]

theorem code_injective (n : ℕ) : Function.Injective (fun C : Program QGate n => C.code QGate.code) :=
  fun _ _ eq => Option.some.inj (by simpa only [decode_code] using congrArg (decode n) eq)

end Description

/-- The generator sees just `1^n`. Its result is the entire serialized circuit for that length. -/
def Uniform {G} (F : ∀ n, Program G n) (encode : ∀ {w}, G w → Word) : Prop :=
  PolyTransduces (fun n => List.replicate n true) (fun n => (F n).code encode)

def PolySize {G} (F : ∀ n, Program G n) : Prop :=
  ∃ c k : ℕ, ∀ n, n + (F n).ancillas + (F n).gates.length ≤ c * (n + 1) ^ k

noncomputable def acceptance (F : ∀ n, Program QGate n) (x : Word) : ℝ :=
  let C := F x.length
  probOne C.output (runQ C.gates (ket (initial x C.ancillas)))

/-- The Born weights of an arbitrary legal circuit retain the initial total mass. -/
theorem runQ_mass {w} (gs : List (QGate w)) (ψ : Amp w) :
    ∑ y, Complex.normSq (runQ gs ψ y) = ∑ y, Complex.normSq (ψ y) := by
  have inner (v : Amp w) : ((∑ y, Complex.normSq (v y) : ℝ) : ℂ) = dotProduct (star v) v := by
    simp [dotProduct, Complex.ofReal_sum, Complex.normSq_eq_conj_mul_self]
  induction gs generalizing ψ with
  | nil => rfl
  | cons g gs ih =>
    change ∑ y, Complex.normSq (runQ gs (g.mat.mulVec ψ) y) = _
    rw [ih]
    apply Complex.ofReal_injective
    rw [inner, inner, Matrix.star_mulVec, Matrix.dotProduct_mulVec, Matrix.vecMul_vecMul,
      ← Matrix.star_eq_conjTranspose, (Matrix.mem_unitaryGroup_iff'.mp g.mat_unitary), Matrix.vecMul_one]

theorem acceptance_mem_unitInterval (F : ∀ n, Program QGate n) (x : Word) :
    acceptance F x ∈ Set.Icc (0 : ℝ) 1 := by
  let C := F x.length
  let b := initial x C.ancillas
  let ψ := runQ C.gates (ket b)
  change 0 ≤ probOne C.output ψ ∧ probOne C.output ψ ≤ 1
  constructor
  · exact Finset.sum_nonneg fun y _ => by split_ifs <;> simp [Complex.normSq_nonneg]
  · calc probOne C.output ψ ≤ ∑ y, Complex.normSq (ψ y) :=
           Finset.sum_le_sum fun y _ => by split_ifs <;> simp [Complex.normSq_nonneg]
         _ = ∑ y, Complex.normSq (ket b y) := runQ_mass C.gates (ket b)
         _ = 1 := by classical simp [ket, apply_ite Complex.normSq]

def BQP : Set DecisionLanguage := {L | ∃ F : ∀ n, Program QGate n,
  Uniform F QGate.code ∧ PolySize F ∧ ∀ x,
    (x ∈ L → (2 : ℝ) / 3 ≤ acceptance F x) ∧
    (x ∉ L → acceptance F x ≤ (1 : ℝ) / 3)}

/-- No input overwrite, and each work wire is assigned at most once. -/
def Fresh {n} (C : Program Nand n) : Prop :=
  (∀ g ∈ C.gates, n ≤ g.dst.val) ∧ C.gates.Pairwise (fun g h => g.dst ≠ h.dst)

def runNand {w : ℕ} (gates : List (Nand w)) (x : Bits w) : Bits w :=
  gates.foldl (fun v g => g.write v) x

def answer (F : ∀ n, Program Nand n) (x : Word) : Fin 2 :=
  let C := F x.length
  runNand C.gates (initial x C.ancillas) C.output

def UniformNand : Set DecisionLanguage := {L | ∃ F : ∀ n, Program Nand n,
  Uniform F Nand.code ∧ PolySize F ∧ (∀ n, Fresh (F n)) ∧ ∀ x, x ∈ L ↔ answer F x = 1}

/-- One reversible NAND gate per assignment, with the same wires and readout. -/
def compile {n} (C : Program Nand n) : Program QGate n :=
  ⟨C.ancillas, C.output, C.gates.map QGate.rnand⟩

theorem compile_code {n} (C : Program Nand n) : (compile C).code QGate.code = C.code Nand.code := by
  simp [compile, Program.code, List.flatMap_map, QGate.code]

/-- Clean initial destinations and single assignment imply exact simulation on basis states.
Intermediate values remain as garbage and are marginalized by the final measurement. -/
theorem compile_run {w} (C : List (Nand w)) (x : Bits w)
    (clean : ∀ g ∈ C, x g.dst = 0) (once : C.Pairwise (fun g h => g.dst ≠ h.dst)) :
    runQ (C.map QGate.rnand) (ket x) = ket (runNand C x) := by
  induction C generalizing x with
  | nil => rfl
  | cons g gs ih =>
    obtain ⟨distinct, tailOnce⟩ := List.pairwise_cons.mp once
    change runQ (gs.map QGate.rnand) ((QGate.rnand g).mat.mulVec (ket x)) =
      ket (runNand gs (g.write x))
    rw [QGate.rnand_ket, g.toggle_eq_write x (clean g List.mem_cons_self)]
    apply ih _ _ tailOnce
    intro h hh
    simp [Nand.write, (distinct h hh).symm, clean h (List.mem_cons_of_mem _ hh)]

theorem compile_acceptance (F : ∀ n, Program Nand n) (fresh : ∀ n, Fresh (F n)) (x : Word) :
    acceptance (fun n => compile (F n)) x = if answer F x = 1 then 1 else 0 := by
  obtain ⟨work, once⟩ := fresh x.length
  unfold acceptance answer
  dsimp only [compile]
  rw [compile_run _ _ (fun g hg => by simp [initial, Nat.not_lt.mpr (work g hg)]) once, probOne_ket]

/-- Unconditional circuit-model inclusion; the same unary-input generator emits the same bytes.
The two different executions (irreversible overwrite vs. complex matrices) agree by `compile_run`. -/
theorem uniformNand_subset_BQP : UniformNand ⊆ BQP := by
  rintro L ⟨F, uniform, size, fresh, accepts⟩
  refine ⟨fun n => compile (F n), ?_, ?_, ?_⟩
  · simpa only [Uniform, compile_code] using uniform
  · simpa only [PolySize, compile, List.length_map] using size
  · intro x
    rw [compile_acceptance F fresh x]
    constructor
    · intro hx
      simp [(accepts x).mp hx]
      norm_num
    · intro hx
      simp [mt (accepts x).mpr hx]

end PEqualBQP.UniformLanguages
