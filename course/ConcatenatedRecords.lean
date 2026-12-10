/-!
# Concatenated records with retained length evidence

The central invariant is that a declared length is a parameter of the same
dependent type as the values and every downstream index.  Comparing two raw
`Nat` fields after concatenation is not enough: the proof that the appended
list has the advertised length must travel with the record.
-/

namespace CourseRecords

universe u

variable {α : Type u} {n m : Nat}

/-- A sample value list together with its declared length and the evidence
that the actual list length equals that declaration. -/
structure Sample (α : Type u) where
  values : List α
  length : Nat
  length_ok : values.length = length

namespace Sample

def ofList (xs : List α) : Sample α where
  values := xs
  length := xs.length
  length_ok := rfl

def empty : Sample α := ofList []

def singleton (value : α) : Sample α := ofList [value]

/-- Concatenate two self-certifying samples.  The returned declared length is
definitionally the sum of the two declared lengths, and the proof is built
from both input certificates rather than reconstructed from bare numbers. -/
def append (left right : Sample α) : Sample α where
  values := left.values ++ right.values
  length := left.length + right.length
  length_ok := by
    rw [List.length_append, left.length_ok, right.length_ok]

end Sample

/-- A `Sample` whose declared length is fixed to the external parameter `n`.

This subtype is the boundary used by downstream consumers.  Passing a bare
`Nat` or a standalone equality proof erases the exact input record; passing
a `Segment` preserves both the values and the certificate scope. -/
abbrev Segment (α : Type u) (n : Nat) :=
  { record : Sample α // record.length = n }

namespace Segment

def record (segment : Segment α n) : Sample α := segment.val

def values (segment : Segment α n) : List α := segment.record.values

def declaredLength (_segment : Segment α n) : Nat := n

@[simp] theorem lengthMatches (segment : Segment α n) :
    segment.record.length = n :=
  segment.property

/-- The actual list length is equal to the same parameter `n` used by
indices and concatenation. -/
@[simp] theorem valuesLength (segment : Segment α n) :
    segment.values.length = n :=
  segment.record.length_ok.trans segment.lengthMatches

def ofList (xs : List α) : Segment α xs.length :=
  ⟨Sample.ofList xs, rfl⟩

def empty : Segment α 0 := ofList []

def singleton (value : α) : Segment α 1 :=
  ⟨Sample.singleton value, rfl⟩

/-- Read a value through a legal index in the parameter range. -/
def get (segment : Segment α n) (index : Fin n) : α :=
  segment.values[index.val]'(by
    rw [segment.valuesLength]
    exact index.isLt)

/-- Computable total lookup by raw position; bounds are checked by the list. -/
def get? (segment : Segment α n) (position : Nat) : Option α :=
  segment.values[position]?

/-- Append two general-length segments while retaining `n + m` as the common
parameter range of the result. -/
def append (left : Segment α n) (right : Segment α m) : Segment α (n + m) :=
  ⟨Sample.append left.record right.record, by
    change left.record.length + right.record.length = n + m
    rw [left.lengthMatches, right.lengthMatches]⟩

@[simp] theorem append_values (left : Segment α n) (right : Segment α m) :
    (left.append right).values = left.values ++ right.values :=
  rfl

@[simp] theorem append_declaredLength (left : Segment α n)
    (right : Segment α m) :
    (left.append right).declaredLength = n + m :=
  rfl

theorem append_valuesLength (left : Segment α n) (right : Segment α m) :
    (left.append right).values.length = n + m :=
  (left.append right).valuesLength

theorem append_get_left_of_lt (left : Segment α n) (right : Segment α m)
    (global : Fin (n + m)) (boundary : global.val < n) :
    (left.append right).get global = left.get ⟨global.val, boundary⟩ := by
  have leftBound : global.val < left.values.length := by
    rw [left.valuesLength]
    exact boundary
  simp [Segment.get, Segment.append_values,
    List.getElem_append_left leftBound]

theorem append_get_right_of_ge (left : Segment α n) (right : Segment α m)
    (global : Fin (n + m)) (boundary : ¬ global.val < n) :
    (left.append right).get global =
      right.get ⟨global.val - n, by omega⟩ := by
  have leftBefore : left.values.length ≤ global.val := by
    rw [left.valuesLength]
    exact Nat.le_of_not_lt boundary
  simp [Segment.get, Segment.append_values, Segment.valuesLength,
    List.getElem_append_right leftBefore]

end Segment

/-! ## Segment-local positioning -/

inductive Side where
  | left
  | right
  deriving DecidableEq, Repr, Inhabited

/-- A valid global position in `n + m` is assigned to exactly one input
segment, together with the corresponding local `Fin` index and the equation
relating global and local positions. -/
inductive Location (n m position : Nat) : Type where
  | inLeft (index : Fin n) (globalPosition : position = index.val)
  | inRight (index : Fin m) (globalPosition : position = n + index.val)

namespace Location

def side : Location n m position → Side
  | .inLeft .. => .left
  | .inRight .. => .right

def localIndex : Location n m position → Nat
  | .inLeft index _ => index.val
  | .inRight index _ => index.val

end Location

/-- Locate a position known to be in the concatenated range.  The decision is
based solely on the boundary `n`; equality of values at the junction never
changes the segment assignment. -/
def locate {n m position : Nat} (valid : position < n + m) :
    Location n m position :=
  if leftBound : position < n then
    .inLeft ⟨position, leftBound⟩ rfl
  else
    have notBefore : n ≤ position := Nat.le_of_not_lt leftBound
    have rightBound : position - n < m := by omega
    have globalEquation : position = n + (position - n) :=
      (Nat.add_sub_cancel' notBefore).symm
    .inRight ⟨position - n, rightBound⟩ globalEquation

theorem locate_eq_left {n m position : Nat} (valid : position < n + m)
    (leftBound : position < n) :
    locate valid = .inLeft ⟨position, leftBound⟩ rfl := by
  unfold locate
  rw [dif_pos leftBound]

theorem locate_eq_right {n m position : Nat} (valid : position < n + m)
    (notLeft : ¬ position < n)
    (rightBound : position - n < m)
    (globalEquation : position = n + (position - n)) :
    locate valid =
      .inRight ⟨position - n, rightBound⟩ globalEquation := by
  unfold locate
  rw [dif_neg notLeft]

theorem locate_left {n m position : Nat} (valid : position < n + m)
    (leftBound : position < n) :
    (locate valid).side = .left := by
  unfold locate
  rw [dif_pos leftBound]
  rfl

theorem locate_right {n m position : Nat} (valid : position < n + m)
    (notLeft : ¬ position < n) :
    (locate valid).side = .right := by
  unfold locate
  rw [dif_neg notLeft]
  rfl

/-! ## Distinguishable reads -/

/-- The dependent result of reading a position from a concatenation.  The
readable constructors carry legal indices and values; the out-of-bounds
constructor carries the failed bound evidence and both boundary lengths. -/
inductive ConcatRead (α : Type u) (n m : Nat)
    (left : Segment α n) (right : Segment α m) (position : Nat) : Type u where
  | foundLeft (index : Fin n) (globalPosition : position = index.val)
      (value : α)
  | foundRight (index : Fin m) (globalPosition : position = n + index.val)
      (value : α)
  | outOfBounds (leftLength rightLength : Nat)
      (notValid : ¬ position < n + m)

namespace ConcatRead

def isReadable : ConcatRead α n m left right position → Bool
  | .foundLeft .. | .foundRight .. => true
  | .outOfBounds .. => false

def side? : ConcatRead α n m left right position → Option Side
  | .foundLeft .. => some .left
  | .foundRight .. => some .right
  | .outOfBounds .. => none

def value? : ConcatRead α n m left right position → Option α
  | .foundLeft _ _ value => some value
  | .foundRight _ _ value => some value
  | .outOfBounds .. => none

end ConcatRead

/-- Check a raw position against the concatenated range and return either a
proven-readable segment result or a distinct out-of-bounds result. -/
def readConcat (left : Segment α n) (right : Segment α m)
    (position : Nat) : ConcatRead α n m left right position :=
  if totalBound : position < n + m then
    match locate totalBound with
    | .inLeft index globalPosition =>
      .foundLeft index globalPosition (left.get index)
    | .inRight index globalPosition =>
      .foundRight index globalPosition (right.get index)
  else
    .outOfBounds n m totalBound

theorem readConcat_left (left : Segment α n) (right : Segment α m)
    (position : Nat) (totalBound : position < n + m)
    (leftBound : position < n) :
    readConcat left right position =
      .foundLeft ⟨position, leftBound⟩ rfl
        (left.get ⟨position, leftBound⟩) := by
  unfold readConcat
  rw [dif_pos totalBound, locate_eq_left totalBound leftBound]

theorem readConcat_right (left : Segment α n) (right : Segment α m)
    (position : Nat) (totalBound : position < n + m)
    (notLeft : ¬ position < n) :
    readConcat left right position =
      .foundRight ⟨position - n, by omega⟩
        (Nat.add_sub_cancel' (Nat.le_of_not_lt notLeft)).symm
        (right.get ⟨position - n, by omega⟩) := by
  unfold readConcat
  have notBefore : n ≤ position := Nat.le_of_not_lt notLeft
  have rightBound : position - n < m := by omega
  have globalEquation : position = n + (position - n) :=
    (Nat.add_sub_cancel' notBefore).symm
  rw [dif_pos totalBound,
    locate_eq_right totalBound notLeft rightBound globalEquation]

theorem readConcat_outOfBounds (left : Segment α n) (right : Segment α m)
    (position : Nat) (notValid : ¬ position < n + m) :
    readConcat left right position = .outOfBounds n m notValid := by
  unfold readConcat
  rw [dif_neg notValid]

/-- A compact, externally inspectable classification.  This is the view used
by local session reports; the dependent `ConcatRead` remains available for
proof-bearing consumers. -/
inductive Classification (α : Type u) where
  | left (localIndex : Nat) (value : α)
  | right (localIndex : Nat) (value : α)
  | outOfBounds (requested totalLength : Nat)
  deriving Repr, BEq

def classify (left : Segment α n) (right : Segment α m)
    (position : Nat) : Classification α :=
  match readConcat left right position with
  | .foundLeft index _ value => .left index.val value
  | .foundRight index _ value => .right index.val value
  | .outOfBounds _ _ _ => .outOfBounds position (n + m)

theorem classify_legal_fin (left : Segment α n) (right : Segment α m)
    (index : Fin (n + m)) :
    classify left right index.val =
      if _boundary : index.val < n then
        Classification.left index.val ((left.append right).get index)
      else
        Classification.right (index.val - n)
          ((left.append right).get index) := by
  have totalBound := index.isLt
  by_cases leftBound : index.val < n
  · rw [dif_pos leftBound, classify,
      readConcat_left left right index.val totalBound leftBound]
    exact congrArg (Classification.left index.val)
      (Segment.append_get_left_of_lt left right index leftBound).symm
  · rw [dif_neg leftBound, classify,
      readConcat_right left right index.val totalBound leftBound]
    exact congrArg (fun value => Classification.right (index.val - n) value)
      (Segment.append_get_right_of_ge left right index leftBound).symm

/-! ## Exact-record confirmation and candidate isolation -/

/-- A receipt pins the exact input `Sample` in its type parameter.  A record
with the same declared length but different values has a different type index
and cannot replace this receipt at a usage point. -/
structure Receipt (α : Type u) (n : Nat) (input : Sample α) where
  segment : Segment α n
  segment_is_input : segment.record = input

namespace Receipt

def ofSegment (segment : Segment α n) : Receipt α n segment.record :=
  ⟨segment, rfl⟩

theorem input_pinned (receipt : Receipt α n input) :
    receipt.segment.record = input :=
  receipt.segment_is_input

theorem same_segment_forces_same_input {input input' : Sample α}
    (first : Receipt α n input) (second : Receipt α n input')
    (sameSegment : first.segment = second.segment) : input = input' := by
  have firstInput := first.input_pinned
  have secondInput := second.input_pinned
  rw [sameSegment] at firstInput
  exact firstInput.symm.trans secondInput

end Receipt

/-- Validate one candidate without changing any previously confirmed record.
A length mismatch is a local, identifiable failure and returns an error; all
existing receipts and independent usage points remain unchanged. -/
def checkCandidate (candidate : Sample α) (expectedLength : Nat) :
    Except String (Segment α expectedLength) :=
  if lengthMatchesCandidate : candidate.length = expectedLength then
    .ok ⟨candidate, lengthMatchesCandidate⟩
  else
    .error s!"candidate length {candidate.length} does not match expected {expectedLength}"

/-! ## Course examples and regression checks -/

def emptyLeft : Segment Nat 0 := Segment.empty

def twoValues : Segment Nat 2 := Segment.ofList [10, 20]

def equalJunctionLeft : Segment Nat 1 := Segment.singleton 7

def equalJunctionRight : Segment Nat 1 := Segment.singleton 7

def equalJunctionConcat : Segment Nat 2 :=
  equalJunctionLeft.append equalJunctionRight

def firstSample : Sample Nat := Sample.ofList [1, 2]

def secondSameLengthSample : Sample Nat := Sample.ofList [3, 4]

def firstSegment : Segment Nat 2 := Segment.ofList [1, 2]

def firstReceipt : Receipt Nat 2 firstSample := Receipt.ofSegment firstSegment

def useConfirmedFirst (receipt : Receipt Nat 2 firstSample) : List Nat :=
  receipt.segment.values

def badCandidate : Sample Nat := Sample.ofList [1, 2, 3]

example : (checkCandidate badCandidate 2).isOk = false := by decide
example : (checkCandidate firstSample 2).isOk = true := by decide

example : emptyLeft.values = [] := rfl
example : twoValues.values = [10, 20] := rfl
example : equalJunctionConcat.values = [7, 7] := rfl
example : equalJunctionConcat.values.length = 2 := rfl

example : classify equalJunctionLeft equalJunctionRight 0 = .left 0 7 := rfl
example : classify equalJunctionLeft equalJunctionRight 1 = .right 0 7 := rfl
example : classify equalJunctionLeft equalJunctionRight 2 = .outOfBounds 2 2 := rfl

example : classify emptyLeft twoValues 0 = .right 0 10 := rfl
example : classify emptyLeft twoValues 1 = .right 1 20 := rfl
example : classify emptyLeft twoValues 2 = .outOfBounds 2 2 := rfl

example : classify twoValues emptyLeft 0 = .left 0 10 := rfl
example : classify twoValues emptyLeft 1 = .left 1 20 := rfl
example : classify twoValues emptyLeft 2 = .outOfBounds 2 2 := rfl

example : firstSample.length = secondSameLengthSample.length := rfl
example : useConfirmedFirst firstReceipt = [1, 2] := rfl

theorem distinct_same_length_records :
    firstSample ≠ secondSameLengthSample := by
  intro equalRecords
  have valuesEqual := congrArg Sample.values equalRecords
  dsimp [firstSample, secondSameLengthSample, Sample.ofList] at valuesEqual
  injection valuesEqual with headEqual _
  omega

theorem equal_values_do_not_choose_segment :
    (locate (n := 1) (m := 1) (position := 1) (by omega)).side = .right := by
  exact locate_right (by omega) (by omega)

theorem locate_when_left_empty {m position : Nat}
    (valid : position < 0 + m) : (locate valid).side = .right :=
  locate_right valid (by omega)

theorem locate_when_right_empty {n position : Nat}
    (valid : position < n + 0) : (locate valid).side = .left :=
  locate_left valid (by omega)

theorem locate_at_boundary_uses_position {n m position : Nat}
    (valid : position < n + m) (atBoundary : position = n) :
    (locate valid).side = .right :=
  locate_right valid (by omega)

end CourseRecords
