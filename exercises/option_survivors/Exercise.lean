/-
Option-list measurement records.

A measurement record is a `List (Option α)`:
* `some x` is an actually recorded sample (a recorded `0` is an ordinary sample
  and must be kept),
* `none` is a missing reading and must be ignored.

`List.filterMap id` is the operation that drops the missing readings and keeps
the recorded values in their original order. The two `#eval` lines below pin
down the difference between a missing value and a recorded zero: the zeros
survive, the `none`s disappear.
-/

-- The recorded zeros are kept; the two missing readings are dropped.
#eval List.filterMap id ([none, some 0, some 1, none, some 0] : List (Option Nat))
-- [0, 1, 0]

-- A segment with a missing reading in the middle still keeps both real zeros.
#eval List.filterMap id ([some 0, none, some 0] : List (Option Nat))
-- [0, 0]

-- A segment containing only missing values leaves no sample at all.
#eval List.filterMap id ([none, none] : List (Option Nat))
-- []

/--
Counting the survivors of two appended segments.

The naive proof `rfl` fails because `filterMap`/`count` do not reduce
definitionally through an append, and `induction a <;> simp_all` gets stuck on
the `cons` case. The actual reason the equality holds is the distributivity of
`filterMap` and `count` over `++`. Unlike a check that would treat `none` as a
default zero, `count` here only sees the values produced by `filterMap id`, so
missing readings never inflate the count.
-/
theorem survivorCount (a b : List (Option Nat)) (q : Nat) :
    (List.filterMap id (a ++ b)).count q =
      (List.filterMap id a).count q + (List.filterMap id b).count q := by
  rw [List.filterMap_append, List.count_append]

/--
Ordering of the survivors of two appended segments.

The kept samples stay in the segment they really came from: first the survivors
of `a`, in order, then the survivors of `b`, in order. This is reported
separately from `survivorCount`: two segmentations can have the same count of a
value while producing different ordered lists (e.g. swapping two non-empty
segments keeps the count sum but moves the samples).
-/
theorem survivorsOrder (a b : List (Option Nat)) :
    List.filterMap id (a ++ b) = List.filterMap id a ++ List.filterMap id b := by
  rw [List.filterMap_append]

/--
A missing reading can never be reported as a recorded zero.

The number of zero survivors is exactly the number of entries that are
literally `some 0`; entries equal to `none` do not contribute. This is the
formal distinction between "missing" and "recorded zero" after aggregation.
-/
theorem missingNeverBecomesZero (xs : List (Option Nat)) :
    (List.filterMap id xs).count 0 = (xs.filter (· == some 0)).length := by
  rw [List.count_filterMap, List.countP_eq_length_filter]
  rfl

/--
Counting a specified value over an arbitrary collection of segments.

`q` is not fixed to zero, the list of segments may contain empty segments,
segments made only of missing values, and segments made only of repeated
values. The count obtained from the flattened record equals the sum of the
per-segment counts, so re-segmenting the same records never changes the total.
-/
theorem countAllSegments (segments : List (List (Option Nat))) (q : Nat) :
    (List.filterMap id segments.flatten).count q =
      (segments.map (fun seg => (List.filterMap id seg).count q)).sum := by
  rw [List.filterMap_flatten, List.count_flatten, List.map_map]
  rfl

/--
Ordering of the survivors over an arbitrary collection of segments.

Together with `countAllSegments` this shows that the public result keeps both
the real order/repetition of the survivors and the per-segment counts, for any
segmentation of the same underlying records.
-/
theorem filterMapFlattenOrder (segments : List (List (Option Nat))) :
    List.filterMap id segments.flatten =
      (segments.map (List.filterMap id)).flatten := by
  rw [List.filterMap_flatten]

/--
Swapping two non-empty segments preserves the count of every value (addition
is commutative) while it may change the ordered list of survivors. This is why
the count conclusion and the order conclusion must be reported separately.
-/
theorem swappedSegmentsCount (a b : List (Option Nat)) (q : Nat) :
    (List.filterMap id (a ++ b)).count q = (List.filterMap id (b ++ a)).count q := by
  rw [survivorCount, survivorCount, Nat.add_comm]

/-
Concrete observations used as ground-truth examples.
-/

example : List.filterMap id ([none, some 0, some 1, none, some 0] : List (Option Nat)) = [0, 1, 0] := rfl
example : List.filterMap id ([some 0, none, some 0] : List (Option Nat)) = [0, 0] := rfl
example : List.filterMap id ([none, none] : List (Option Nat)) = ([] : List Nat) := rfl

-- A recorded zero is an ordinary sample and is kept (existence is preserved).
example : 0 ∈ List.filterMap id ([some 0] : List (Option Nat)) := by simp

/--
Generic version of `survivorCount` over any `BEq` element type and any
option-producing map. A downstream exercise can reuse this lemma directly
instead of re-proving the distribution for one concrete input.
-/
theorem filterMapCountAppendGeneral {α β : Type} [BEq β]
    (f : α → Option β) (a b : List α) (q : β) :
    (List.filterMap f (a ++ b)).count q =
      (List.filterMap f a).count q + (List.filterMap f b).count q := by
  rw [List.filterMap_append, List.count_append]
