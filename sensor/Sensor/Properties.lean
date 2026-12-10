/-
# Public, transformation-agnostic guarantees

These theorems are stated for an arbitrary transformation `f`, so they cover
every legal transformation, including the constant function that maps every
sample to a single value. They pin down:

* genuine zero samples keep their fixed `ok` attribution;
* the two missing reasons remain distinct after any transformation;
* when two inputs collide under `f`, each source still yields its own success
  fact rather than the missing reason being read off the final value.
-/

import Sensor.Domain
import Sensor.Transform
import Sensor.Batch

namespace Sensor

/--
A genuine zero sample is an `ok` reading carrying exactly the transformed
zero, for any transformation.
-/
theorem public_zero_ok (f : Reading → Reading) :
    statusOf (mapRecord f (some { sample := some 0 })) = Status.ok (f 0) :=
  rfl

/--
After any transformation the two missing shapes still collapse to `none`, and
they remain classified as two distinct statuses rather than being guessed from
the shared final value.
-/
theorem public_two_missing_distinct (f : Reading → Reading) :
    statusOf (mapRecord f none) = Status.noReport ∧
    statusOf (mapRecord f (some { sample := none })) =
      Status.reportWithoutReading :=
  ⟨rfl, rfl⟩

/--
Both missing shapes flatten to `none`, matching the single-option collapse.
-/
theorem public_missing_flatten_none (f : Reading → Reading) :
    flatten (mapRecord f none) = none ∧
    flatten (mapRecord f (some { sample := none })) = none :=
  ⟨rfl, rfl⟩

/--
The two missing reasons are structurally different and never conflated.
-/
theorem public_missing_reasons_differ :
    MissingReason.noReport ≠ MissingReason.reportWithoutReading := by
  intro h
  contradiction

/--
For a constant transformation, every genuine sample produces the same output
value, but each source still produces its own independently-attested success.
-/
theorem public_constant_transform (c : Reading) (s t : Reading) :
    flatten (mapRecord (fun _ => c) (some { sample := some s })) = some c ∧
    flatten (mapRecord (fun _ => c) (some { sample := some t })) = some c :=
  ⟨rfl, rfl⟩

/--
Even when `f s = f t` for distinct inputs, the two transformed records are
equal as values while both are attested successes; the collision does not
turn either one into a missing entry.
-/
theorem public_collision_still_success (f : Reading → Reading) (s t : Reading)
    (h : f s = f t) :
    mapRecord f (some { sample := some s }) =
      mapRecord f (some { sample := some t }) ∧
    flatten (mapRecord f (some { sample := some s })) = some (f s) ∧
    flatten (mapRecord f (some { sample := some t })) = some (f t) := by
  constructor
  · exact map_independent_success f s t h
  · constructor
    · rfl
    · rfl

/--
A missing reason is recovered from the source record alone, never from the
last flattened value. Here both a no-report and a report-without-reading
flatten to `none`, but their reasons differ.
-/
theorem public_missing_reason_from_source (_f : Reading → Reading) :
    missingReason none flatten_none = MissingReason.noReport ∧
    missingReason (some { sample := none }) flatten_none =
      MissingReason.reportWithoutReading :=
  ⟨rfl, rfl⟩

/--
Generic batch contract for an arbitrary transformation: every resolved entry's
reading equals the flattened transformed source record.
-/
theorem public_batch_contract (f : Reading → Reading) (rs : List Record) :
    batchReadings f rs = rs.map (fun r => flatten (mapRecord f r)) :=
  batchReadings_spec f rs

end Sensor
