import PEqualBQP.Defs

namespace PEqualBQP.Outside.L_end_4

open PEqualBQP.UniformLanguages
open Turing

private abbrev Cfg (s : ℕ) := TM0.Cfg (Option Bool) (Fin (s + 1))

private def liftCfg {s : ℕ} (z : Cfg s) : Cfg (s + 1) :=
  ⟨z.q.castSucc, z.Tape⟩

private def flipOutputMachine {s : ℕ} (M : Machine s) : Machine (s + 1) := fun q a =>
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
        intro m
        induction m with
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

end PEqualBQP.Outside.L_end_4

theorem PEqualBQP.Outside.L_end_4 :
    ∀ L : PEqualBQP.UniformLanguages.DecisionLanguage,
      L ∈ PEqualBQP.UniformLanguages.P →
        Lᶜ ∈ PEqualBQP.UniformLanguages.P := by
  rintro L ⟨f, ⟨s, M, c, k, hrun⟩, hmem⟩
  refine ⟨fun x => !(f x), ⟨s + 1, PEqualBQP.Outside.L_end_4.flipOutputMachine M, c + 1, k, fun x => ?_⟩, fun x => ?_⟩
  · rcases hrun x with ⟨z, ⟨⟨⟨steps, heval⟩, hle⟩⟩, hhalt, hright⟩
    have hsim := PEqualBQP.Outside.L_end_4.flip_sim_iter M steps (Turing.TM0.init (x.map some)) z heval
    have hinit : PEqualBQP.Outside.L_end_4.liftCfg (s := s) (Turing.TM0.init (x.map some)) =
        Turing.TM0.init (x.map some) := rfl
    rw [hinit] at hsim
    obtain ⟨hhead, hrtail⟩ := PEqualBQP.Outside.L_end_4.flip_head_eq_some (z := z) (b := f x) (by simpa using hright)
    have hMnone : M z.q z.Tape.head = none := by
      simp only [Turing.TM0.step, Option.map_eq_none_iff] at hhalt
      exact hhalt
    let z' : PEqualBQP.Outside.L_end_4.Cfg (s + 1) :=
      ⟨Fin.last (s + 1), z.Tape.write (some (!(f x)))⟩
    have hlast : Turing.TM0.step (PEqualBQP.Outside.L_end_4.flipOutputMachine M)
        (PEqualBQP.Outside.L_end_4.liftCfg z) = some z' := by
      rw [hhead] at hMnone
      simp [Turing.TM0.step, PEqualBQP.Outside.L_end_4.flipOutputMachine,
        PEqualBQP.Outside.L_end_4.liftCfg, hhead, hMnone, z']
    refine ⟨z', ⟨⟨⟨steps + 1, ?_⟩, ?_⟩⟩, ?_, ?_⟩
    · change (fun v => v.bind (Turing.TM0.step (PEqualBQP.Outside.L_end_4.flipOutputMachine M)))^[steps + 1]
          (some (Turing.TM0.init (x.map some))) = some z'
      rw [Function.iterate_succ_apply', hsim, Option.bind_some, hlast]
    · have hpos : 1 ≤ (x.length + 1) ^ k := Nat.one_le_pow k (x.length + 1) (Nat.succ_pos _)
      have hmul : c * (x.length + 1) ^ k + 1 ≤ (c + 1) * (x.length + 1) ^ k := by
        rw [Nat.add_mul, Nat.one_mul]
        exact Nat.add_le_add_left hpos _
      exact le_trans (Nat.add_le_add_right hle 1) hmul
    · simp [Turing.TM0.step, PEqualBQP.Outside.L_end_4.flipOutputMachine, z']
    · change Turing.ListBlank.cons (some (!(f x))) z.Tape.right =
          Turing.ListBlank.mk [some (!(f x))]
      rw [hrtail]
      rfl
  · change x ∉ L ↔ !(f x) = true
    rw [hmem x]
    cases f x <;> decide
