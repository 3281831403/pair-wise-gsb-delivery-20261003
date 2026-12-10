/-
# Applying a legal data transformation

A legal transformation is any total function on readings. The point of the
theorems here is that nothing is assumed about the function: in particular it
need not be injective, so two different inputs may be mapped to the same value.

The transformation is applied to genuine samples only. Both missing reasons
(no report, and report without reading) are preserved as the same structural
absence and are never reconstructed by looking at the final flattened value.
-/

import Sensor.Domain

namespace Sensor

/--
Apply a transformation `f` to the reading carried by a report.

A report without a reading is unchanged; the transformation never invents one.
-/
def mapReport (f : Reading → Reading) : Report → Report
  | { sample := none } => { sample := none }
  | { sample := some s } => { sample := some (f s) }

/--
Apply a transformation to a whole two-layer record.

The two missing layers are kept structurally distinct:

* a missing outer layer stays a missing outer layer;
* a present report without a reading stays a present report without a reading;
* a genuine sample `s` becomes the genuine sample `f s`.
-/
def mapRecord (f : Reading → Reading) : Record → Record
  | none => none
  | some rep => some (mapReport f rep)

/-- The transformation acts on the flattened reading by functorial mapping. -/
theorem map_flatten (f : Reading → Reading) (r : Record) :
    flatten (mapRecord f r) = (flatten r).map f := by
  cases r with
  | none => rfl
  | some rep =>
      cases rep with
      | mk sample =>
          cases sample with
          | none => rfl
          | some _ => rfl

/-- A legal transformation preserves the three-way status classification. -/
theorem map_status (f : Reading → Reading) (r : Record) :
    statusOf (mapRecord f r) =
      match statusOf r with
      | Status.noReport => Status.noReport
      | Status.reportWithoutReading => Status.reportWithoutReading
      | Status.ok t => Status.ok (f t) := by
  cases r with
  | none => rfl
  | some rep =>
      cases rep with
      | mk sample =>
          cases sample with
          | none => rfl
          | some _ => rfl

/--
A genuine sample is transformed pointwise. Even when `f s = f t` for `s ≠ t`,
the two source samples still produce independent, separately-attested facts.
-/
theorem map_preserves_ok (f : Reading → Reading) (s : Reading) :
    statusOf (mapRecord f (some { sample := some s })) = Status.ok (f s) :=
  rfl

/-- Missing outer layer is preserved by any transformation. -/
theorem map_preserves_no_report (f : Reading → Reading) :
    mapRecord f none = none :=
  rfl

/-- A report without a reading is preserved by any transformation. -/
theorem map_preserves_report_without_reading (f : Reading → Reading) :
    mapRecord f (some { sample := none }) = some { sample := none } :=
  rfl

/--
Flattening after transforming is the same as mapping the flattened value.
This is the public, transformation-agnostic contract: it holds for *every*
function `f`, including the constant function that sends every sample to the
same reading.
-/
theorem flatten_map_comm (f : Reading → Reading) (r : Record) :
    flatten (mapRecord f r) = Option.map f (flatten r) :=
  map_flatten f r

/--
The two missing reasons are not inferred from the final value: after any
transformation, a record that flattened to `none` still flattens to `none`.
-/
theorem map_preserves_missing (f : Reading → Reading) (r : Record)
    (h : flatten r = none) : flatten (mapRecord f r) = none := by
  rw [map_flatten, h]
  rfl

/--
The missing reason itself is unchanged by a transformation, so the two
distinct causes of `none` remain distinguishable.
-/
theorem map_preserves_missing_reason (f : Reading → Reading) (r : Record)
    (h : flatten r = none) :
    missingReason (mapRecord f r) (map_preserves_missing f r h) =
      missingReason r h := by
  cases r with
  | none => rfl
  | some rep =>
      cases rep with
      | mk sample =>
          cases sample with
          | none => rfl
          | some _ => contradiction

/--
A transformed genuine sample is never confused with a missing record: if the
source carried a sample, the transformed record carries a sample too.
-/
theorem map_ok_never_missing (f : Reading → Reading) (r : Record) (s : Reading)
    (h : flatten r = some s) :
    ∃ t, flatten (mapRecord f r) = some t := by
  rw [map_flatten, h]
  exact ⟨f s, rfl⟩

/--
Pointwise success facts are independent of injectivity. If `f s = f t`, the
two transformed records are equal, but each still carries its own source
attestation `s` versus `t`.
-/
theorem map_independent_success (f : Reading → Reading) (s t : Reading)
    (h : f s = f t) :
    mapRecord f (some { sample := some s }) =
      mapRecord f (some { sample := some t }) := by
  simp only [mapRecord, mapReport]
  rw [h]

end Sensor
