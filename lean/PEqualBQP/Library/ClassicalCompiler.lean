import PEqualBQP.Defs.UniformLanguages

/-!
# Classical Compiler Foundations (`TM0` & Fresh `NAND` Gadgets)

Provides zero-`sorry` reusable lemmas for `PEqualBQP.UniformLanguages` without modifying
the frozen `PEqualBQP.Defs` environment hash:

1. Exact `runNand` composition (`runNand_append`), wire preservation (`runNand_preserved`),
   and single-assignment `Fresh` preservation (`fresh_append`).
2. Complete basis of fresh single-assignment `Nand` Boolean gadgets (`notGate`, `andGates`,
   `orGates`, `xorGates`, `muxGates`) with exact truth-table proofs on clean work wires.
3. Exact `TM0` complement compiler (`flipOutputMachine`, `P_compl`): every language in `P`
   has its complement in `P` with `+1` state and `+1` transition step.
4. `TM0` trivial languages (`empty_in_P`, `univ_in_P`) and simulation helpers preparing the
   remaining unary-serialized `TM0 → UniformNand` compiler theorem (`L-end-7`).
-/

namespace PEqualBQP.UniformLanguages.ClassicalCompiler

open Turing

section NandCombinators

variable {w : ℕ}

@[simp]
theorem runNand_nil (x : Bits w) : runNand [] x = x := rfl

@[simp]
theorem runNand_cons (g : Nand w) (gs : List (Nand w)) (x : Bits w) :
    runNand (g :: gs) x = runNand gs (g.write x) := rfl

theorem runNand_append (gs₁ gs₂ : List (Nand w)) (x : Bits w) :
    runNand (gs₁ ++ gs₂) x = runNand gs₂ (runNand gs₁ x) := by
  simp [runNand, List.foldl_append]

/-- Any wire never targeted by `gs` keeps its initial value under `runNand`. -/
theorem runNand_preserved (gs : List (Nand w)) (x : Bits w) (i : Fin w)
    (h : ∀ g ∈ gs, g.dst ≠ i) : runNand gs x i = x i := by
  induction gs generalizing x with
  | nil => rfl
  | cons g gs ih =>
    rw [runNand_cons, ih]
    · simp [Nand.write, (h g List.mem_cons_self).symm]
    · intro g' hg'
      exact h g' (List.mem_cons_of_mem _ hg')

/-- Appending two single-assignment gate lists with disjoint destinations stays `Pairwise`. -/
theorem pairwise_dst_append {gs₁ gs₂ : List (Nand w)}
    (h₁ : gs₁.Pairwise fun a b => a.dst ≠ b.dst)
    (h₂ : gs₂.Pairwise fun a b => a.dst ≠ b.dst)
    (hdisj : ∀ a ∈ gs₁, ∀ b ∈ gs₂, a.dst ≠ b.dst) :
    (gs₁ ++ gs₂).Pairwise fun a b => a.dst ≠ b.dst :=
  List.pairwise_append.mpr ⟨h₁, h₂, hdisj⟩

/-- `NOT(a) = NAND(a, a)`. -/
def notGate (a dst : Fin w) (h : a ≠ dst) : Nand w :=
  ⟨a, a, dst, h, h⟩

theorem notGate_write (a dst : Fin w) (h : a ≠ dst) (x : Bits w) :
    (notGate a dst h).write x dst = 1 - x a := by
  have bit : ∀ v : Fin 2, 1 - v * v = 1 - v := by decide
  simp [notGate, Nand.write, Nand.value, bit]

/-- Two-gate fresh `AND(a, b) = NOT(NAND(a, b))` using scratch wire `t`. -/
def andGates (a b t dst : Fin w)
    (hat : a ≠ t) (hbt : b ≠ t) (htd : t ≠ dst) : List (Nand w) :=
  [⟨a, b, t, hat, hbt⟩, notGate t dst htd]

theorem andGates_eval (a b t dst : Fin w)
    (hat : a ≠ t) (hbt : b ≠ t) (htd : t ≠ dst) (x : Bits w) :
    runNand (andGates a b t dst hat hbt htd) x dst = x a * x b := by
  have bit : ∀ u v : Fin 2, 1 - (1 - u * v) * (1 - u * v) = u * v := by decide
  simp [andGates, notGate, Nand.write, Nand.value, bit]

/-- Three-gate fresh `OR(a, b) = NAND(NOT a, NOT b)` using scratch wires `ta, tb`. -/
def orGates (a b ta tb dst : Fin w)
    (hata : a ≠ ta) (hbtb : b ≠ tb) (_hbt : b ≠ ta)
    (_htatb : ta ≠ tb) (htad : ta ≠ dst) (htbd : tb ≠ dst) : List (Nand w) :=
  [notGate a ta hata, notGate b tb hbtb, ⟨ta, tb, dst, htad, htbd⟩]

theorem orGates_eval (a b ta tb dst : Fin w)
    (hata : a ≠ ta) (hbtb : b ≠ tb) (hbt : b ≠ ta)
    (htatb : ta ≠ tb) (htad : ta ≠ dst) (htbd : tb ≠ dst) (x : Bits w) :
    runNand (orGates a b ta tb dst hata hbtb hbt htatb htad htbd) x dst =
      1 - (1 - x a) * (1 - x b) := by
  have bit : ∀ u v : Fin 2, 1 - (1 - u * u) * (1 - v * v) = 1 - (1 - u) * (1 - v) := by decide
  simp [orGates, notGate, Nand.write, Nand.value, hbt, htatb, bit]

/-- Four-gate fresh `XOR(a, b)` using scratch wires `t1, t2, t3`. -/
def xorGates (a b t1 t2 t3 dst : Fin w)
    (ha1 : a ≠ t1) (hb1 : b ≠ t1)
    (ha2 : a ≠ t2) (h12 : t1 ≠ t2)
    (hb3 : b ≠ t3) (h13 : t1 ≠ t3)
    (h2d : t2 ≠ dst) (h3d : t3 ≠ dst) : List (Nand w) :=
  [ ⟨a, b, t1, ha1, hb1⟩,
    ⟨a, t1, t2, ha2, h12⟩,
    ⟨b, t1, t3, hb3, h13⟩,
    ⟨t2, t3, dst, h2d, h3d⟩ ]

theorem xorGates_eval (a b t1 t2 t3 dst : Fin w)
    (ha1 : a ≠ t1) (hb1 : b ≠ t1)
    (ha2 : a ≠ t2) (h12 : t1 ≠ t2)
    (hb3 : b ≠ t3) (h13 : t1 ≠ t3) (hb2 : b ≠ t2) (h23 : t2 ≠ t3)
    (h2d : t2 ≠ dst) (h3d : t3 ≠ dst) (x : Bits w) :
    runNand (xorGates a b t1 t2 t3 dst ha1 hb1 ha2 h12 hb3 h13 h2d h3d) x dst = x a + x b := by
  have bit : ∀ u v : Fin 2,
      1 - (1 - u * (1 - u * v)) * (1 - v * (1 - u * v)) = u + v := by decide
  simp [xorGates, Nand.write, Nand.value, ha1, hb1, hb2, h12, h23, bit]

/-- Four-gate fresh `MUX(sel, x1, x0) = if sel = 1 then x1 else x0`. -/
def muxGates (sel x1 x0 ns t1 t0 dst : Fin w)
    (hsns : sel ≠ ns)
    (hs1 : sel ≠ t1) (hx11 : x1 ≠ t1)
    (hns0 : ns ≠ t0) (hx00 : x0 ≠ t0)
    (h1d : t1 ≠ dst) (h0d : t0 ≠ dst) : List (Nand w) :=
  [ notGate sel ns hsns,
    ⟨sel, x1, t1, hs1, hx11⟩,
    ⟨ns, x0, t0, hns0, hx00⟩,
    ⟨t1, t0, dst, h1d, h0d⟩ ]

theorem muxGates_eval (sel x1 x0 ns t1 t0 dst : Fin w)
    (hsns : sel ≠ ns) (hx1ns : x1 ≠ ns) (hx0ns : x0 ≠ ns)
    (hs1 : sel ≠ t1) (hx11 : x1 ≠ t1) (hns1 : ns ≠ t1) (hx01 : x0 ≠ t1)
    (hns0 : ns ≠ t0) (hx00 : x0 ≠ t0) (h10 : t1 ≠ t0)
    (h1d : t1 ≠ dst) (h0d : t0 ≠ dst) (x : Bits w) :
    runNand (muxGates sel x1 x0 ns t1 t0 dst hsns hs1 hx11 hns0 hx00 h1d h0d) x dst =
      if x sel = 1 then x x1 else x x0 := by
  have bit : ∀ s u v : Fin 2,
      1 - (1 - s * u) * (1 - (1 - s * s) * v) = if s = 1 then u else v := by decide
  simp [muxGates, notGate, Nand.write, Nand.value, hsns, hx1ns, hx0ns, hns1, hx01, h10, bit]

end NandCombinators

section TM0Closure

private abbrev Cfg (s : ℕ) := TM0.Cfg (Option Bool) (Fin (s + 1))

private def liftCfg {s : ℕ} (z : Cfg s) : Cfg (s + 1) :=
  ⟨z.q.castSucc, z.Tape⟩

/-- Append one fresh halting state that negates the single output bit under the head. -/
def flipOutputMachine {s : ℕ} (M : Machine s) : Machine (s + 1) := fun q a =>
  Fin.lastCases
    none
    (fun q0 =>
      match M q0 a with
      | some (q', act) => some (q'.castSucc, act)
      | none =>
        match a with
        | some b => some (Fin.last (s + 1), .write (some (!b)))
        | none => none)
    q

private theorem flip_sim_step {s : ℕ} (M : Machine s) (c₁ c₂ : Cfg s)
    (h : TM0.step M c₁ = some c₂) :
    TM0.step (flipOutputMachine M) (liftCfg c₁) = some (liftCfg c₂) := by
  simp only [TM0.step, Option.map_eq_some_iff] at h ⊢
  rcases h with ⟨⟨q', act⟩, hm, rfl⟩
  refine ⟨(q'.castSucc, act), ?_, ?_⟩
  · simp [flipOutputMachine, liftCfg, hm]
  · cases act <;> rfl

private theorem flip_sim_iter {s : ℕ} (M : Machine s) :
    ∀ (k : ℕ) (c₁ c₂ : Cfg s),
      (fun v => v.bind (TM0.step M))^[k] (some c₁) = some c₂ →
      (fun v => v.bind (TM0.step (flipOutputMachine M)))^[k] (some (liftCfg c₁)) =
        some (liftCfg c₂)
  | 0, c₁, c₂, h => by
    simp only [Function.iterate_zero_apply, Option.some.injEq] at h ⊢
    rw [h]
  | k + 1, c₁, c₂, h => by
    rw [Function.iterate_succ_apply] at h ⊢
    cases hs : TM0.step M c₁ with
    | none =>
      simp only [Option.bind_some, hs] at h
      have hnone : ∀ m, (fun v : Option (Cfg s) => v.bind (TM0.step M))^[m] none = none := by
        intro m; induction m with
        | zero => rfl
        | succ m ihm => rw [Function.iterate_succ_apply, Option.bind_none, ihm]
      rw [hnone] at h
      cases h
    | some mid =>
      simp only [Option.bind_some, hs] at h
      have hs' := flip_sim_step M c₁ mid hs
      simp only [Option.bind_some, hs']
      exact flip_sim_iter M k mid c₂ h

private theorem flip_head_eq_some {s : ℕ} {z : Cfg s} {b : Bool}
    (hr : z.Tape.right₀ = ListBlank.mk [some b]) :
    z.Tape.head = some b ∧ z.Tape.right = ListBlank.mk [] := by
  have h1 := congrArg ListBlank.head hr
  have h2 := congrArg ListBlank.tail hr
  constructor
  · simpa [Tape.right₀] using h1
  · simpa [Tape.right₀] using h2

/-- `P` is closed under complement (`L-end-4`). -/
theorem P_compl : ∀ L : DecisionLanguage, L ∈ P → Lᶜ ∈ P := by
  rintro L ⟨f, ⟨s, M, c, k, hrun⟩, hmem⟩
  refine ⟨fun x => !(f x), ⟨s + 1, flipOutputMachine M, c + 1, k, fun x => ?_⟩, fun x => ?_⟩
  · rcases hrun x with ⟨z, ⟨⟨⟨steps, heval⟩, hle⟩⟩, hhalt, hright⟩
    have hsim := flip_sim_iter M steps (TM0.init (x.map some)) z heval
    have hinit : liftCfg (s := s) (TM0.init (x.map some)) = TM0.init (x.map some) := by
      rfl
    rw [hinit] at hsim
    obtain ⟨hhead, hrtail⟩ := flip_head_eq_some (z := z) (b := f x) (by simpa using hright)
    have hMnone : M z.q z.Tape.head = none := by
      simp only [TM0.step, Option.map_eq_none_iff] at hhalt
      exact hhalt
    let z' : Cfg (s + 1) :=
      ⟨Fin.last (s + 1), z.Tape.write (some (!(f x)))⟩
    have hlast : TM0.step (flipOutputMachine M) (liftCfg z) = some z' := by
      rw [hhead] at hMnone
      simp [TM0.step, flipOutputMachine, liftCfg, hhead, hMnone, z']
    refine ⟨z', ⟨⟨⟨steps + 1, ?_⟩, ?_⟩⟩, ?_, ?_⟩
    · change (fun v => v.bind (TM0.step (flipOutputMachine M)))^[steps + 1]
          (some (TM0.init (x.map some))) = some z'
      rw [Function.iterate_succ_apply', hsim, Option.bind_some, hlast]
    · have hpos : 1 ≤ (x.length + 1) ^ k := Nat.one_le_pow k (x.length + 1) (Nat.succ_pos _)
      have hmul : c * (x.length + 1) ^ k + 1 ≤ (c + 1) * (x.length + 1) ^ k := by
        rw [Nat.add_mul, Nat.one_mul]
        exact Nat.add_le_add_left hpos _
      exact le_trans (Nat.add_le_add_right hle 1) hmul
    · simp [TM0.step, flipOutputMachine, z']
    · change ListBlank.cons (some (!(f x))) z.Tape.right = ListBlank.mk [some (!(f x))]
      rw [hrtail]
      rfl
  · change x ∉ L ↔ !(f x) = true
    rw [hmem x]
    cases f x <;> decide

private def constMachine (b : Bool) : Machine 1 := fun q a =>
  match q.val, a with
  | 0, some _ => some (0, .move .right)
  | 0, none => some (1, .write (some b))
  | _, _ => none

private theorem scan_const (b : Bool) (xs : Word) (left : ListBlank (Option Bool)) :
    ∃ l, (fun v => v.bind (TM0.step (constMachine b)))^[xs.length]
      (some ⟨0, Tape.mk' left (ListBlank.mk (xs.map some))⟩) =
      some ⟨0, Tape.mk' l (ListBlank.mk [])⟩ := by
  induction xs generalizing left with
  | nil => exact ⟨left, rfl⟩
  | cons a xs ih =>
    have hs : TM0.step (constMachine b) ⟨0, Tape.mk' left (ListBlank.mk ((a :: xs).map some))⟩ =
        some ⟨0, Tape.mk' (left.cons (some a)) (ListBlank.mk (xs.map some))⟩ := rfl
    simpa only [List.length_cons, Function.iterate_succ_apply, Option.bind_some, hs]
      using ih (left.cons (some a))

/-- Constant Boolean languages (`∅` and `Set.univ`) belong to `P`. -/
theorem const_in_P (b : Bool) : {_x : Word | b = true} ∈ P := by
  refine ⟨fun _ => b, ⟨1, constMachine b, 1, 1, fun x => ?_⟩, fun _ => Iff.rfl⟩
  obtain ⟨l, hs⟩ := scan_const b x (ListBlank.mk [])
  refine ⟨⟨1, ⟨some b, l, ListBlank.mk []⟩⟩, ⟨⟨⟨x.length + 1, ?_⟩, ?_⟩⟩, rfl, rfl⟩
  · change (fun v => v.bind (TM0.step (constMachine b)))^[x.length + 1]
        (some ⟨0, Tape.mk' (ListBlank.mk []) (ListBlank.mk (x.map some))⟩) =
        some ⟨1, ⟨some b, l, ListBlank.mk []⟩⟩
    rw [Function.iterate_succ_apply', hs]
    rfl
  · simp

theorem empty_in_P : (0 : DecisionLanguage) ∈ P := by
  have h : (0 : DecisionLanguage) = {_x : Word | false = true} := by
    ext x
    exact ⟨fun hx => False.elim hx, fun hx => Bool.false_ne_true hx⟩
  rw [h]; exact const_in_P false

theorem univ_in_P : (Set.univ : Set Word) ∈ P := by
  have h : (Set.univ : Set Word) = {_x : Word | true = true} := by ext x; simp
  rw [h]; exact const_in_P true

end TM0Closure

end PEqualBQP.UniformLanguages.ClassicalCompiler
