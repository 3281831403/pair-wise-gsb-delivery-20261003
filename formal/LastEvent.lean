/-!
Formal model for segmented last-event confirmation.

The Python implementation uses the same ordered-fold semantics: every segment
is scanned from left to right; an empty segment leaves the previously confirmed
payload and source segment untouched.  Presence is explicit, so a valid payload
`0` is `Presence.found` with `some 0`, never `Presence.empty`.
-/

namespace LastEvent

universe u

inductive Presence where
  | empty
  | found
  deriving DecidableEq, Repr

structure Decision (α : Type u) where
  presence : Presence
  value : Option α
  segmentIndex : Option Nat
  eventIndex : Option Nat
  segmentCount : Nat
  eventCount : Nat
  deriving DecidableEq, Repr

def Decision.empty (α : Type u) : Decision α :=
  { presence := Presence.empty
    value := none
    segmentIndex := none
    eventIndex := none
    segmentCount := 0
    eventCount := 0 }

def foldSegmentAux {α : Type u} (segmentIndex : Nat) :
    Decision α → Nat → List α → Decision α
  | current, _localIndex, [] =>
      { current with segmentCount := segmentIndex + 1 }
  | current, localIndex, event :: rest =>
      let updated : Decision α :=
        { current with
          presence := Presence.found
          value := some event
          segmentIndex := some segmentIndex
          eventIndex := some localIndex
          segmentCount := segmentIndex + 1
          eventCount := current.eventCount + 1 }
      foldSegmentAux segmentIndex updated (localIndex + 1) rest

def foldSegment {α : Type u} (state : Decision α) (segmentIndex : Nat)
    (events : List α) : Decision α :=
  foldSegmentAux segmentIndex state 0 events

def foldSegments {α : Type u} :
    Nat → Decision α → List (List α) → Decision α
  | _startIndex, state, [] => state
  | startIndex, state, segment :: rest =>
      foldSegments (startIndex + 1)
        (foldSegment state startIndex segment) rest

def resolveSegments {α : Type u} (segments : List (List α)) : Decision α :=
  foldSegments 0 (Decision.empty α) segments

def lastOption {α : Type u} : List α → Option α
  | [] => none
  | [event] => some event
  | _ :: rest => lastOption rest

def lastNonemptySegmentIndex : Nat → List (List α) → Option Nat
  | _index, [] => none
  | index, segment :: rest =>
      match lastNonemptySegmentIndex (index + 1) rest with
      | some source => some source
      | none => if segment.isEmpty then none else some index

def lastValueOf {α : Type u} : Option α → List α → Option α
  | accumulator, [] => accumulator
  | _, event :: rest => lastValueOf (some event) rest

theorem lastValueOf_append {α : Type u} (accumulator : Option α)
    (left right : List α) :
    lastValueOf accumulator (left ++ right) =
      lastValueOf (lastValueOf accumulator left) right := by
  induction left generalizing accumulator with
  | nil => rfl
  | cons event tail ih =>
      simp [lastValueOf, ih]

theorem lastValueOf_irrel {α : Type u} (accumulator : Option α)
    (events : List α) (nonempty : events ≠ []) :
    lastValueOf accumulator events = lastOption events := by
  induction events generalizing accumulator with
  | nil => contradiction
  | cons event rest ih =>
      rw [lastValueOf]
      cases rest with
      | nil => rfl
      | cons next tail =>
          exact ih (some event) (by simp)

theorem foldSegmentAux_value {α : Type u} (segmentIndex : Nat)
    (state : Decision α) (localIndex : Nat) (events : List α) :
    (foldSegmentAux segmentIndex state localIndex events).value =
      match events with
      | [] => state.value
      | _ => lastOption events := by
  induction events generalizing state localIndex with
  | nil => rfl
  | cons event rest ih =>
      rw [foldSegmentAux]
      cases rest with
      | nil => rfl
      | cons next tail =>
          exact ih _ _

theorem foldSegment_value {α : Type u} (state : Decision α)
    (segmentIndex : Nat) (events : List α) :
    (foldSegment state segmentIndex events).value =
      match events with
      | [] => state.value
      | _ => lastOption events := by
  exact foldSegmentAux_value segmentIndex state 0 events

theorem foldSegment_value_lastValueOf {α : Type u} (state : Decision α)
    (segmentIndex : Nat) (events : List α) :
    (foldSegment state segmentIndex events).value =
      lastValueOf state.value events := by
  rw [foldSegment_value]
  cases events with
  | nil => rfl
  | cons event rest =>
      exact (lastValueOf_irrel state.value (event :: rest) (by simp)).symm

theorem foldSegments_lastValueOf {α : Type u} (startIndex : Nat)
    (state : Decision α) (segments : List (List α)) :
    (foldSegments startIndex state segments).value =
      lastValueOf state.value segments.flatten := by
  induction segments generalizing state startIndex with
  | nil => rfl
  | cons segment rest ih =>
      rw [foldSegments, ih, foldSegment_value_lastValueOf, List.flatten_cons]
      exact (lastValueOf_append state.value segment rest.flatten).symm

theorem resolveSegments_last_value {α : Type u} (segments : List (List α)) :
    (resolveSegments segments).value = lastOption segments.flatten := by
  rw [resolveSegments, foldSegments_lastValueOf]
  cases segments.flatten with
  | nil => rfl
  | cons head tail => exact lastValueOf_irrel none (head :: tail) (by simp)

theorem grouping_preserves_last_record {α : Type u} (segments : List (List α)) :
    (resolveSegments segments).value =
      (resolveSegments [segments.flatten]).value := by
  rw [resolveSegments_last_value segments]
  rw [resolveSegments_last_value [segments.flatten]]
  simp

theorem zero_is_present_not_empty :
    (resolveSegments [[0], [], []] : Decision Nat).presence = Presence.found := by
  decide

theorem zero_value_is_some_zero :
    (resolveSegments [[1, 2], [0], [], []] : Decision Nat).value = some 0 := by
  decide

theorem zero_source_survives_trailing_empty_segments :
    (resolveSegments [[1, 2], [0], [], []] : Decision Nat).segmentIndex =
      some 1 := by
  decide

theorem main_last_survives_empty_tail :
    (resolveSegments [[1, 2], []] : Decision Nat).value = some 2 := by
  decide

theorem empty_tail_does_not_create_event :
    (resolveSegments [[], []] : Decision Nat).presence = Presence.empty := by
  decide

theorem no_segments_is_empty :
    (resolveSegments ([] : List (List Nat))).presence = Presence.empty := by
  decide

theorem consecutive_equal_zero_segments_keep_zero :
    (resolveSegments [[0], [0]] : Decision Nat).value = some 0 := by
  decide

theorem source_index_matches_last_nonempty_segment
    {α : Type u} (segments : List (List α)) :
    (resolveSegments segments).segmentIndex =
      lastNonemptySegmentIndex 0 segments := by
  have foldSegment_source : ∀ {β : Type u} (state : Decision β) (index : Nat)
      (events : List β),
      (foldSegment state index events).segmentIndex =
        if events.isEmpty then state.segmentIndex else some index := by
    intro β state index events
    have aux_source : ∀ (current : Decision β) (localIndex : Nat)
        (rest : List β),
        (foldSegmentAux index current localIndex rest).segmentIndex =
          if rest.isEmpty then current.segmentIndex else some index := by
      intro current localIndex rest
      induction rest generalizing current localIndex with
      | nil => rfl
      | cons event tail ih =>
          rw [foldSegmentAux, ih]
          simp
    exact aux_source state 0 events

  have foldSegments_source : ∀ {β : Type u} (startIndex : Nat) (state : Decision β)
      (segments : List (List β)),
      (foldSegments startIndex state segments).segmentIndex =
        match lastNonemptySegmentIndex startIndex segments with
        | some source => some source
        | none => state.segmentIndex := by
    intro β startIndex state segments
    induction segments generalizing startIndex state with
    | nil => rfl
    | cons segment rest ih =>
        rw [foldSegments, ih, foldSegment_source]
        simp only [lastNonemptySegmentIndex]
        cases h_later : lastNonemptySegmentIndex (startIndex + 1) rest with
        | some source => rfl
        | none =>
            cases segment with
            | nil => rfl
            | cons event tail => rfl

  have h_source := foldSegments_source 0 (Decision.empty α) segments
  simp only [resolveSegments] at h_source ⊢
  rw [h_source]
  cases lastNonemptySegmentIndex 0 segments with
  | some source => rfl
  | none => rfl

end LastEvent
