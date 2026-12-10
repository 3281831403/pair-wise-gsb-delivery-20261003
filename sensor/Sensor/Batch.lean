/-
# Batches of records with independent, source-attested results

A batch is a finite list of short records. Each entry is resolved independently:

* a genuine sample yields a confirmed reading, together with a proof that ties
  that exact result to its source record;
* each of the two missing shapes yields its own missing reason, again tied to
  the source record;
* results are stored per entry rather than as one global proof, so one entry
  that cannot be interpreted never invalidates the others.

All reasoning is generic over the transformation `f`, so the public guarantees
also cover the constant transformation that maps every sample to the same value.
-/

import Sensor.Domain
import Sensor.Transform

namespace Sensor

/--
The result of resolving one entry, carrying its own evidence.

Every constructor stores the source record `r` so the result is attributable to
the exact candidate it came from, rather than being guessed from a final value.
-/
inductive EntryResult (f : Reading → Reading) : Record → Type where
  | /-- A genuine sample `s` was transformed to `f s`. -/
    ok (r : Record) (s : Reading)
      (hsrc : flatten r = some s) : EntryResult f r
  | /-- No report was received for this entry. -/
    noReport (r : Record)
      (hsrc : r = none) : EntryResult f r
  | /-- A report was received but carried no reading. -/
    reportWithoutReading (r : Record)
      (hsrc : r = some { sample := none }) : EntryResult f r

/-- The transformed reading stored in an entry result. -/
def EntryResult.reading {f : Reading → Reading} {r : Record} :
    EntryResult f r → Option Reading
  | EntryResult.ok _ s _ => some (f s)
  | EntryResult.noReport _ _ => none
  | EntryResult.reportWithoutReading _ _ => none

/-- The entry reading agrees with flattening the transformed source record. -/
theorem EntryResult.reading_spec {f : Reading → Reading} {r : Record}
    (e : EntryResult f r) :
    e.reading = flatten (mapRecord f r) := by
  cases e with
  | ok s hsrc =>
      rw [EntryResult.reading, map_flatten, hsrc]
      rfl
  | noReport hsrc =>
      rw [EntryResult.reading, map_flatten, hsrc]
      rfl
  | reportWithoutReading hsrc =>
      rw [EntryResult.reading, map_flatten, hsrc]
      rfl

/--
Resolve a single record. The result is computable by structural case
analysis, so every well-formed entry produces its own evidence without
depending on any other entry.
-/
def resolve (f : Reading → Reading) : (r : Record) → EntryResult f r
  | none => EntryResult.noReport none rfl
  | some { sample := none } =>
      EntryResult.reportWithoutReading (some { sample := none }) rfl
  | some { sample := some s } =>
      EntryResult.ok (some { sample := some s }) s rfl

/-- Resolution always produces a result whose reading matches the transform. -/
theorem resolve_spec (f : Reading → Reading) (r : Record) :
    (resolve f r).reading = flatten (mapRecord f r) :=
  EntryResult.reading_spec (resolve f r)

/--
Resolve a whole batch. Each list element keeps its independent evidence; a
failure to interpret one element does not invalidate the others because every
element is constructed separately.
-/
def resolveBatch (f : Reading → Reading) (rs : List Record) :
    List (Σ r : Record, EntryResult f r) :=
  rs.map fun r => ⟨r, resolve f r⟩

/-- The resolved batch has one entry per source record, in order. -/
theorem resolveBatch_length (f : Reading → Reading) (rs : List Record) :
    (resolveBatch f rs).length = rs.length := by
  simp [resolveBatch]

/-- Each resolved entry points back at the source record at the same index. -/
theorem resolveBatch_source (f : Reading → Reading) (rs : List Record)
    (i : Fin rs.length) :
    ((resolveBatch f rs).get (Fin.cast (resolveBatch_length f rs).symm i)).fst =
      rs.get i := by
  simp [resolveBatch, Fin.cast]

/--
Extract just the transformed readings. Both missing shapes contribute `none`,
which is exactly the collapsed single-option view.
-/
def batchReadings (f : Reading → Reading) (rs : List Record) :
    List (Option Reading) :=
  (resolveBatch f rs).map fun e => e.2.reading

/-- The collapsed batch view is pointwise the flattened transformed records. -/
theorem batchReadings_spec (f : Reading → Reading) (rs : List Record) :
    batchReadings f rs = rs.map (fun r => flatten (mapRecord f r)) := by
  simp [batchReadings, resolveBatch, resolve_spec]

/--
One confirmed sample: its source record, the original sample observed, and a
non-dependent proof that the source genuinely carried that sample.
-/
structure Confirmed where
  source : Record
  sample : Reading
  backed : flatten source = some sample

/-- The function used by `confirmedReadings` to keep only genuine samples. -/
private def keepConfirmed (f : Reading → Reading)
    (y : Σ r : Record, EntryResult f r) : Option Confirmed :=
  match y with
  | ⟨r, EntryResult.ok _ s h⟩ => some ⟨r, s, h⟩
  | _ => none

/--
Filter a batch down to the entries confirmed as genuine samples. Missing
entries are simply omitted, so a single unproven candidate never blocks the
confirmed results.
-/
def confirmedReadings (f : Reading → Reading)
    (rs : List Record) : List Confirmed :=
  (resolveBatch f rs).filterMap (keepConfirmed f)

/-- A kept confirmation is always backed by a genuine source sample. -/
theorem keepConfirmed_backed (f : Reading → Reading)
    (y : Σ r, EntryResult f r) (c : Confirmed)
    (_h : keepConfirmed f y = some c) :
    flatten c.source = some c.sample :=
  c.backed

/-- Every confirmed reading is backed by a genuine source sample. -/
theorem confirmedReadings_backed (f : Reading → Reading) (rs : List Record) :
    ∀ (x : Confirmed), x ∈ confirmedReadings f rs →
      ∃ s, flatten x.source = some s := by
  intro x hx
  have hmem : ∃ y, y ∈ resolveBatch f rs ∧ keepConfirmed f y = some x :=
    (List.mem_filterMap.mp hx)
  rcases hmem with ⟨_, _, hkeep⟩
  have := keepConfirmed_backed f _ x hkeep
  exact ⟨x.sample, this⟩

/--
The constant transformation is legal. Mapping every sample to one fixed value
still yields one independently-attested success per genuine source sample.
-/
theorem const_transform_ok (c : Reading) (rs : List Record) :
    batchReadings (fun _ => c) rs =
      rs.map (fun r => (flatten r).map (fun _ => c)) := by
  simp [batchReadings_spec, map_flatten]

end Sensor
