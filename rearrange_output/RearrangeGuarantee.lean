import Init

/-!
# RearrangeGuarantee

Published general guarantee for the pure rearrangement step used by the
lecture notes.

The naive demonstration only used pairwise-distinct samples, for which
comparing value sets is indistinguishable from comparing multiplicities.
Once duplicates occur the value-set-only check is unsound: `[2, 5]` and
`[2, 5, 5]` list the same value set `{2, 5}` but the second list contains one
extra `5`, so the two lists are not position rearrangements of each other.

This module records the kernel-checked guarantee in three parts:

1. positional rearrangement is `List.Perm`, and it is equivalent to equality
   of per-value multiplicities (`List.perm_iff_count`);
2. equal value sets with different duplicate counts are rejected;
3. a target value that cannot be obtained has multiplicity `0`, and a
   rearrangement preserves membership/count for every target value.

Concrete integer samples built from `2` and `5` instantiate the general
declarations below, so the concrete regression cases are cross-checked
against the published guarantee rather than checked in isolation.
-/

namespace RearrangeLab

/-- Information that only records which values occur (membership), with no
    multiplicity data. This is the "value-set-only" input. -/
def SameValueSet {A : Type u} (l r : List A) : Prop :=
  ∀ x : A, x ∈ l ↔ x ∈ r

/-- Multiplicity-aware agreement: every value occurs the same number of
    times in both lists. -/
def SameMultiplicity {A : Type u} [BEq A] [LawfulBEq A] (l r : List A) : Prop :=
  ∀ x : A, List.count x l = List.count x r

/-- Agreement of multiplicities on an explicit finite list of sample points. -/
def CountsAgreeOn {A : Type u} [BEq A] (points : List A) (l r : List A) : Prop :=
  ∀ x ∈ points, List.count x l = List.count x r

/-- **Published guarantee (position rearrangement).** Two lists are
    rearrangements of the same positions (`List.Perm`) exactly when every
    value has the same multiplicity in both lists. -/
theorem rearrangement_iff_multiplicity {A : Type u} [BEq A] [LawfulBEq A]
    (l r : List A) : List.Perm l r ↔ SameMultiplicity l r :=
  List.perm_iff_count

/-- A rearrangement preserves the multiplicity of an arbitrary target value. -/
theorem rearrangement_preserves_count {A : Type u} [BEq A] [LawfulBEq A]
    {l r : List A} (h : List.Perm l r) (x : A) :
    List.count x l = List.count x r :=
  List.Perm.count_eq h x

/-- A target value that cannot be obtained (is absent) has multiplicity zero. -/
theorem absent_target_count_zero {A : Type u} [BEq A] [LawfulBEq A]
    {x : A} {l : List A} (h : x ∉ l) : List.count x l = 0 :=
  List.count_eq_zero_of_not_mem h

/-- A rearrangement preserves whether an arbitrary target value is obtainable. -/
theorem rearrangement_preserves_membership {A : Type u}
    {l r : List A} (h : List.Perm l r) (x : A) :
    x ∈ l ↔ x ∈ r :=
  List.Perm.mem_iff h

/-- Agreement on the finitely many values occurring in either list already
    implies agreement for *every* target value: outside `l ++ r` both counts
    are zero. This is the lemma that lets a short downstream declaration
    consume a finite set of per-sample multiplicity conclusions. -/
theorem multiplicity_of_agree_on_union {A : Type u} [BEq A] [LawfulBEq A]
    (l r : List A) (h : CountsAgreeOn (l ++ r) l r) :
    SameMultiplicity l r := by
  intro x
  by_cases hx : x ∈ l ++ r
  · exact h x hx
  · have hl : x ∉ l := fun hm => hx (List.mem_append_left r hm)
    have hr : x ∉ r := fun hm => hx (List.mem_append_right l hm)
    rw [absent_target_count_zero hl, absent_target_count_zero hr]

section ConcreteTwoFive

/-- Headline regression data: the value set `{2, 5}` is shared, but the right
    list keeps one extra duplicate of `5`; the multiplicities differ. -/
def demoTwoFiveBase : List Nat := [2, 5]

/-- Same value set as `demoTwoFiveBase`, with one extra `5`. -/
def demoTwoFiveExtraFive : List Nat := [2, 5, 5]

/-- Duplicate-preserving pair: `[2, 5, 2]` and `[2, 2, 5]`. -/
def demoTwoFiveDuplicatedLeft : List Nat := [2, 5, 2]

def demoTwoFiveDuplicatedRight : List Nat := [2, 2, 5]

/-- The two concrete lists really do expose the same value set. -/
theorem demo_same_value_set :
    SameValueSet demoTwoFiveBase demoTwoFiveExtraFive := by
  intro x
  unfold demoTwoFiveBase demoTwoFiveExtraFive
  simp only [List.mem_cons, List.mem_nil_iff, or_false]
  constructor
  · rintro (h2 | h5)
    · exact Or.inl h2
    · exact Or.inr (Or.inl h5)
  · rintro (h2 | h5 | h5')
    · exact Or.inl h2
    · exact Or.inr h5
    · exact Or.inr h5'

/-- The duplicate `5` changes its multiplicity from one to two. -/
theorem demo_multiplicity_at_five_differs :
    List.count 5 demoTwoFiveBase ≠ List.count 5 demoTwoFiveExtraFive := by
  decide

/-- Therefore the value-set-equal pair is **not** a rearrangement. -/
theorem demo_not_rearrangement :
    ¬ List.Perm demoTwoFiveBase demoTwoFiveExtraFive := by
  decide

/-- The duplicate-preserving pair is accepted as a rearrangement. -/
theorem demo_duplicates_preserved_is_rearrangement :
    List.Perm demoTwoFiveDuplicatedLeft demoTwoFiveDuplicatedRight := by
  decide

/-- The rejected concrete sample is checked against the published generic
    equivalence itself. -/
theorem demo_rejected_crosscheck_generic :
    List.Perm demoTwoFiveBase demoTwoFiveExtraFive ↔
      SameMultiplicity demoTwoFiveBase demoTwoFiveExtraFive :=
  rearrangement_iff_multiplicity _ _

/-- The accepted concrete sample is checked against the same generic
    declaration. -/
theorem demo_accepted_crosscheck_generic :
    List.Perm demoTwoFiveDuplicatedLeft demoTwoFiveDuplicatedRight ↔
      SameMultiplicity demoTwoFiveDuplicatedLeft demoTwoFiveDuplicatedRight :=
  rearrangement_iff_multiplicity _ _

/-- A target value absent from both concrete lists has multiplicity zero. -/
theorem demo_missing_target_ninety_nine :
    List.count 99 demoTwoFiveBase = 0 ∧
      List.count 99 demoTwoFiveExtraFive = 0 := by
  decide

/-- For a verified rearrangement, even an arbitrary target outside the
    sampled values has equal multiplicity on both sides. -/
theorem demo_missing_target_preserved :
    List.count 99 demoTwoFiveDuplicatedLeft =
      List.count 99 demoTwoFiveDuplicatedRight :=
  rearrangement_preserves_count
    demo_duplicates_preserved_is_rearrangement 99

/-- A short downstream declaration that directly consumes four independently
    checked per-sample multiplicity conclusions. -/
theorem demo_consumer_uses_point_facts :
    List.count 2 demoTwoFiveDuplicatedLeft =
        List.count 2 demoTwoFiveDuplicatedRight ∧
      List.count 5 demoTwoFiveDuplicatedLeft =
        List.count 5 demoTwoFiveDuplicatedRight := by
  have h2l : List.count 2 demoTwoFiveDuplicatedLeft = 2 := by decide
  have h2r : List.count 2 demoTwoFiveDuplicatedRight = 2 := by decide
  have h5l : List.count 5 demoTwoFiveDuplicatedLeft = 1 := by decide
  have h5r : List.count 5 demoTwoFiveDuplicatedRight = 1 := by decide
  exact ⟨h2l.trans h2r.symm, h5l.trans h5r.symm⟩

/-- The value-set-only candidate claim is refuted by the concrete `2`/`5`
    witness: equal value sets, but no positional rearrangement. -/
theorem value_set_alone_is_not_rearrangement :
    SameValueSet demoTwoFiveBase demoTwoFiveExtraFive ∧
      ¬ List.Perm demoTwoFiveBase demoTwoFiveExtraFive :=
  ⟨demo_same_value_set, demo_not_rearrangement⟩

end ConcreteTwoFive

end RearrangeLab
