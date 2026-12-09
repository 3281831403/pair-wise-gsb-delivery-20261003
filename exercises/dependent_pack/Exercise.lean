/-
Dependent-pack exercise.

The first `pack` definition is the original course fixture: a subtype that
stores only a natural number together with the proof that it is the length of
the input list.  It is useful for length arithmetic, but it does not retain the
input values.  Two different lists with the same length therefore produce the
same dependent pair.  The `Segment` record below keeps the values, the declared
length and the equality proof in one record so an append result can still be
consumed downstream without losing either the exact values or the length
evidence.
-/

import Std

namespace DependentPack

/-- The original course fixture: only the declared length is retained. -/
def pack (xs : List Nat) : { n : Nat // n = xs.length } :=
  ⟨xs.length, rfl⟩

-- An empty segment has the checkable zero-length proof.
#eval (pack ([] : List Nat)).val
-- A non-empty example reduces to its concrete length.
#eval (pack [7, 7, 0, 9]).val

/-- Appending two samples adds their declared lengths.  This is not definitional
for the subtype: the append length lemma is needed to close the downstream
consumer goal. -/
theorem packAppend (a b : List Nat) :
    (pack (a ++ b)).val = (pack a).val + (pack b).val := by
  simp [pack, List.length_append]

/-- The same length lemma for a three-way append. -/
theorem packAppendAssoc (a b c : List Nat) :
    (pack ((a ++ b) ++ c)).val = (pack a).val + (pack b).val + (pack c).val := by
  simp [pack, List.length_append, Nat.add_assoc]

/-- Two inputs of the same length are indistinguishable to the length-only
subtype.  This is exactly why the richer `Segment` record is needed for
downstream consumers that also need the actual values. -/
theorem pack_same_length_value_eq (a b : List Nat) (h : a.length = b.length) :
    (pack a).val = (pack b).val := by
  simp [pack, h]

/-- A packed sample that keeps the values, the declared length and the length
proof together. -/
structure Segment (α : Type) where
  values : List α
  declared : Nat
  proof : declared = values.length

/-- Construct a segment whose declared length is proved equal to its values. -/
def segment (values : List α) : Segment α :=
  ⟨values, values.length, rfl⟩

/-- The canonical empty segment together with its zero-length evidence. -/
def emptySegment (α : Type) : Segment α :=
  ⟨[], 0, rfl⟩

@[simp] theorem segment_values (values : List α) : (segment values).values = values := rfl

@[simp] theorem segment_declared (values : List α) : (segment values).declared = values.length := rfl

theorem emptySegment_declared (α : Type) : (emptySegment α).declared = 0 := rfl

theorem emptySegment_values (α : Type) : (emptySegment α).values = [] := rfl

theorem emptySegment_length (α : Type) :
    (emptySegment α).declared = (emptySegment α).values.length := rfl

/-- The record's length evidence can be handed to a consumer that expects a
subtype proof. -/
def Segment.evidence (s : Segment α) : { n : Nat // n = s.values.length } :=
  ⟨s.declared, s.proof⟩

/-- Append two records while preserving values, declared length and proof. -/
def appendSegment (a b : Segment α) : Segment α :=
  ⟨a.values ++ b.values, a.declared + b.declared, by
    rw [a.proof, b.proof, List.length_append]⟩

@[simp] theorem appendSegment_values (a b : Segment α) :
    (appendSegment a b).values = a.values ++ b.values := rfl

@[simp] theorem appendSegment_declared (a b : Segment α) :
    (appendSegment a b).declared = a.declared + b.declared := rfl

theorem appendSegment_length (a b : Segment α) :
    (appendSegment a b).values.length = a.values.length + b.values.length := by
  rw [appendSegment_values, List.length_append]

/-- The merged record again satisfies its declared length evidence.  A consumer
that requires `declared = values.length` can use this directly. -/
theorem appendSegment_evidence (a b : Segment α) :
    (appendSegment a b).declared = (appendSegment a b).values.length := by
  rw [appendSegment_declared, appendSegment_values, a.proof, b.proof, List.length_append]

/-- Position side for the two-segment boundary. -/
inductive Side where
  | left
  | right
  deriving Repr, DecidableEq

/-- Locate a natural index by its valid position, never by a value comparison.
The left side owns indices `[0, a.length)` and the right side owns
`[a.length, a.length + b.length)`. -/
def sideAt (a b : Segment α) (i : Nat) : Option Side :=
  if i < a.values.length then
    some Side.left
  else if i < a.values.length + b.values.length then
    some Side.right
  else
    none

theorem sideAt_left (a b : Segment α) (i : Nat) (h : i < a.values.length) :
    sideAt a b i = some Side.left := by
  simp [sideAt, h]

theorem sideAt_right (a b : Segment α) (i : Nat)
    (hleft : ¬ i < a.values.length)
    (hright : i < a.values.length + b.values.length) :
    sideAt a b i = some Side.right := by
  simp [sideAt, hleft, hright]

/-- Exactly the out-of-bounds indices report `none`; every legal index reports
a readable position. -/
theorem sideAt_none_iff (a b : Segment α) (i : Nat) :
    sideAt a b i = none ↔ a.values.length + b.values.length ≤ i := by
  unfold sideAt
  by_cases h1 : i < a.values.length
  · simp [h1]
    omega
  · by_cases h2 : i < a.values.length + b.values.length
    · simp [h1, h2]
    · simp [h1, h2]
      omega

/-- Optional read of the merged values.  `none` is the out-of-bounds result,
while `some x` carries the value at a valid index. -/
def read (a b : Segment α) (i : Nat) : Option α :=
  (a.values ++ b.values)[i]?

/-- A legal left index reads the corresponding left value for any element type. -/
theorem read_left (a b : Segment α) (i : Fin a.values.length) :
    read a b i.val = some (a.values.get i) := by
  rw [read, List.getElem?_append_left i.isLt, List.getElem?_eq_getElem i.isLt, List.get_eq_getElem]

/-- A legal right index reads the corresponding right value for any element type. -/
theorem read_right (a b : Segment α) (j : Fin b.values.length) :
    read a b (a.values.length + j.val) = some (b.values.get j) := by
  simp [read, Nat.add_sub_cancel_left]

theorem read_none_iff (a b : Segment α) (i : Nat) :
    read a b i = none ↔ a.values.length + b.values.length ≤ i := by
  simp [read, List.length_append]

theorem read_some_iff (a b : Segment α) (i : Nat) :
    (∃ x, read a b i = some x) ↔ i < a.values.length + b.values.length := by
  constructor
  · rintro ⟨x, hx⟩
    have hnot : ¬ a.values.length + b.values.length ≤ i := by
      intro hge
      have hn : read a b i = none := (read_none_iff a b i).2 hge
      rw [hn] at hx
      contradiction
    omega
  · intro h
    have h' : i < (a.values ++ b.values).length := by
      simpa [List.length_append] using h
    exact ⟨(a.values ++ b.values)[i], List.getElem?_eq_getElem h'⟩

/-- A dependent locator: every legal merged index becomes either a left index
or a right index with the corresponding validity proof. -/
def locate (a b : Segment α) (i : Fin (a.values.length + b.values.length)) :
    Sum (Fin a.values.length) (Fin b.values.length) :=
  if h : i.val < a.values.length then
    Sum.inl ⟨i.val, h⟩
  else
    Sum.inr ⟨i.val - a.values.length, by
      have hi : i.val < a.values.length + b.values.length := i.isLt
      omega⟩

theorem locate_left (a b : Segment α) (i : Fin (a.values.length + b.values.length))
    (h : i.val < a.values.length) :
    locate a b i = Sum.inl ⟨i.val, h⟩ := by
  simp [locate, h]

/-- Even when the last left value and the first right value are the same, the
two positions are still classified by their valid indices. -/
theorem boundary_same_value_still_separate
    (a b : Segment Nat) (x : Nat)
    (haLen : 0 < a.values.length) (hbLen : 0 < b.values.length)
    (_ha : a.values.getLast? = some x) (_hb : b.values.head? = some x) :
    sideAt a b (a.values.length - 1) = some Side.left ∧
      sideAt a b a.values.length = some Side.right := by
  constructor
  · apply sideAt_left
    omega
  · apply sideAt_right <;> omega

/-- An empty right segment keeps the original legal left reads. -/
theorem empty_right_left_read (a : Segment α) (i : Nat) (h : i < a.values.length) :
    sideAt a (emptySegment α) i = some Side.left := by
  apply sideAt_left
  simpa [emptySegment] using h

/-- The index immediately after a non-empty left segment is out of bounds when
the right segment is empty. -/
theorem empty_right_emits_none (a : Segment α) :
    sideAt a (emptySegment α) a.values.length = none := by
  rw [sideAt_none_iff]
  simp [emptySegment]

/-- An empty left segment shifts every legal index to the right segment. -/
theorem empty_left_right_read (b : Segment α) (i : Nat) (h : i < b.values.length) :
    sideAt (emptySegment α) b i = some Side.right := by
  apply sideAt_right <;> simp [emptySegment] <;> omega

theorem eq_of_segment_eq (a b : List Nat) (h : segment a = segment b) : a = b := by
  have hv := congrArg Segment.values h
  simpa [segment] using hv

/-- A confirmed record is identified by its values, not merely by its declared
length.  Two same-length records with different values are distinct. -/
theorem same_declared_length_not_same_record (a b : List Nat)
    (_hlen : (segment a).declared = (segment b).declared) (hne : a ≠ b) :
    segment a ≠ segment b := by
  intro h
  exact hne (eq_of_segment_eq a b h)

-- Concrete boundary observations.  The value `9` appears on both sides of the
-- boundary; the index still decides the side.
example : sideAt (segment [4, 9]) (segment [9, 2]) 1 = some Side.left := by
  apply sideAt_left
  simp

example : sideAt (segment [4, 9]) (segment [9, 2]) 2 = some Side.right := by
  apply sideAt_right <;> simp

example : read (segment [4, 9]) (segment [9, 2]) 1 = some 9 := by
  simpa using read_left (segment [4, 9]) (segment [9, 2]) ⟨1, by simp⟩

example : read (segment [4, 9]) (segment [9, 2]) 2 = some 9 := by
  simpa using read_right (segment [4, 9]) (segment [9, 2]) ⟨0, by simp⟩

example : read (segment [4, 9]) (segment [9, 2]) 4 = none := by
  rw [read_none_iff]
  simp

example : segment [7, 7, 0, 9] ≠ segment [7, 7, 0, 8] := by
  apply same_declared_length_not_same_record <;> simp

end DependentPack
