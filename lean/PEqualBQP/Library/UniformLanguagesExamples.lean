import PEqualBQP.Library.UniformLanguages

/-! End-to-end witnesses and boundary cases for the two decision models. -/

namespace PEqualBQP.UniformLanguages.Examples

open Turing

private abbrev BlankList := ListBlank (Option Bool)
private abbrev Config (s : ℕ) := TM0.Cfg (Option Bool) (Fin (s + 1))
private abbrev tick {s} (M : Machine s) (v : Option (Config s)) := v.bind (TM0.step M)

private def pos {s} (q : Fin (s + 1)) (left : BlankList) (xs : Word) : Config s :=
  ⟨q, Tape.mk' left (ListBlank.mk (xs.map some))⟩

/-- Scanning a suffix costs exactly one transition per bit. -/
private theorem scan {s} (M : Machine s) (q : Fin (s + 1))
    (move : ∀ b, M q (some b) = some (q, .move .right)) (xs : Word) (left : BlankList) :
    ∃ l, (tick M)^[xs.length] (some (pos q left xs)) = some (pos q l []) := by
  induction xs generalizing left with
  | nil => exact ⟨left, rfl⟩
  | cons b xs ih =>
    have step : tick M (some (pos q left (b :: xs))) = some (pos q (left.cons (some b)) xs) := by
      change (M q (some b)).map _ = _
      rw [move]
      rfl
    simpa only [List.length_cons, Function.iterate_succ_apply, step] using ih (left.cons (some b))

/-- Combining a scan with a fixed sequence of finishing transitions. -/
private theorem finish {s} {M : Machine s} {xs out : Word} {mid z : Config s} {i j bound : ℕ}
    (pre : (tick M)^[i] (some (TM0.init (xs.map some))) = some mid)
    (post : (tick M)^[j] (some mid) = some z) (halt : TM0.step M z = none)
    (result : z.Tape.right₀ = ListBlank.mk (out.map some)) (time : j + i ≤ bound) :
    OutputsWithin M xs out bound := by
  exact ⟨z, ⟨⟨⟨j + i, by change (tick M)^[j+i] _ = _; rwa [Function.iterate_add_apply, pre]⟩,
    time⟩⟩, halt, result⟩

/-- The generators for all input lengths emit the same header `1000`.
The machine scans to the first blank and writes the four bits from right to left. -/
private def generator : Machine 7 := fun q a =>
  match q.val with
  | 0 => if a.isSome then some (0, .move .right) else some (1, .write (some false))
  | 1 => some (2, .move .left)
  | 2 => some (3, .write (some false))
  | 3 => some (4, .move .left)
  | 4 => some (5, .write (some false))
  | 5 => some (6, .move .left)
  | 6 => some (7, .write (some true))
  | _ => none

private def family (n : ℕ) : Program Nand n := ⟨1, ⟨0, by omega⟩, []⟩

private theorem family_uniform : Uniform family Nand.code := by
  refine ⟨7, generator, 7, 1, fun n => ?_⟩
  let xs := List.replicate n true
  obtain ⟨l, hs⟩ := scan generator 0 (fun _ => rfl) xs (ListBlank.mk [])
  let mid := pos (s := 7) 0 l []
  let z : Config 7 := ⟨7, ⟨some true, l.tail.tail.tail, ListBlank.mk [some false, some false, some false]⟩⟩
  apply finish (i := xs.length) (j := 7) (mid := mid) (z := z) hs
  · rfl
  · rfl
  · rfl
  · simp [xs]; omega

/-- A decider stores the leading bit in its finite control, scans to the end,
and writes that bit. The empty input takes one transition and produces zero. -/
private def decider : Machine 3 := fun q a =>
  match q.val, a with
  | 0, none => some (3, .write (some false))
  | 0, some b => some (if b then 2 else 1, .move .right)
  | 1, some _ => some (1, .move .right)
  | 2, some _ => some (2, .move .right)
  | 1, none => some (3, .write (some false))
  | 2, none => some (3, .write (some true))
  | _, _ => none

def firstBit : DecisionLanguage := {xs | xs.head? = some true}

theorem firstBit_in_P : firstBit ∈ P := by
  refine ⟨fun xs => xs.headD false, ⟨3, decider, 1, 1, fun xs => ?_⟩, fun xs => ?_⟩
  · cases xs with
    | nil =>
      apply finish (i := 0) (j := 1) (mid := TM0.init [])
        (z := ⟨3, ⟨some false, ListBlank.mk [], ListBlank.mk []⟩⟩) <;> rfl
    | cons b xs =>
      let q : Fin 4 := if b then 2 else 1
      have trans (a : Bool) : decider q (some a) = some (q, .move .right) := by cases b <;> rfl
      obtain ⟨l, hs⟩ := scan decider q trans xs (ListBlank.mk [some b])
      have first : tick decider (some (TM0.init ((b :: xs).map some))) =
          some (pos q (ListBlank.mk [some b]) xs) := by cases b <;> rfl
      apply finish (i := xs.length + 1) (j := 1) (mid := pos q l [])
        (z := ⟨3, ⟨some b, l, ListBlank.mk []⟩⟩)
      · simpa only [id_eq, Function.iterate_succ_apply, first] using hs
      · cases b <;> rfl
      · rfl
      · rfl
      · simp [Nat.add_comm]
  · change xs.head? = some true ↔ xs.headD false = true
    cases xs with
    | nil => decide
    | cons b xs => simp

theorem firstBit_in_uniformNand : firstBit ∈ UniformNand := by
  refine ⟨family, family_uniform, ⟨1, 1, fun n => by simp [family]⟩,
    fun _ => ⟨fun _ hg => False.elim (List.not_mem_nil hg), List.Pairwise.nil⟩, fun xs => ?_⟩
  change xs.head? = some true ↔ answer family xs = 1
  cases xs with
  | nil => decide
  | cons b xs => cases b <;> simp [answer, family, runNand, initial]

theorem firstBit_in_BQP : firstBit ∈ BQP := uniformNand_subset_BQP firstBit_in_uniformNand

/-- Explicit input and dirty-target checks for the two distinct NAND semantics. -/
private def nand3 : Nand 3 := ⟨0, 1, 2, by decide, by decide⟩

example : ∀ a b : Bool, nand3.write (initial [a, b] 1) 2 = (if a && b then 0 else 1) := by decide
example : nand3.toggle (fun _ => 1) 2 = 1 ∧ nand3.write (fun _ => 1) 2 = 0 := by decide
example : Description.decode 0 [false, false, false] = none := by decide

end PEqualBQP.UniformLanguages.Examples
