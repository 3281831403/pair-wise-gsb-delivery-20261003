/-
# Two-layer missing state for sensor readings

A polling round produces a record with two layers of optional state:

* `none` at the outer layer means no report was received at all this round.
* `some report` where the report carries `none` means a report was received,
  but it did not contain a reading.
* `some report` where the report carries `some sample` means a genuine sample
  was obtained. In particular `some 0` is a perfectly valid reading: the inner
  option, rather than the numeric value, decides whether data is present.

Collapsing the two layers into a single option loses the distinction between
the two missing reasons: both "no report" and "report without reading" become
`none`. The richer `Status` view keeps them apart.
-/

namespace Sensor

/-- A reading reported by the sensor. Any value, including `0`, is valid. -/
abbrev Reading : Type := Int

/--
A report for one polling round.

* `none`: the report carried no reading;
* `some s`: the report carried the genuine sample `s`.
-/
structure Report where
  sample : Option Reading

/--
The raw record of a polling round, with two layers of optional state.

* `none`: no report was received this round;
* `some r`: a report `r` was received.
-/
abbrev Record : Type := Option Report

/--
Collapse a two-layer record into a single optional reading.

Both missing situations yield `none`:

* no report (`none`), and
* a report without a reading (`some { sample := none }`).

Only a report that actually carries a sample yields `some s`, and a genuine
zero sample is preserved as `some 0`.
-/
def flatten : Record → Option Reading
  | none => none
  | some { sample := none } => none
  | some { sample := some s } => some s

/-- The three ways a round can turn out, keeping the two missing reasons apart. -/
inductive Status where
  | /-- No report was received this round. -/
    noReport : Status
  | /-- A report was received, but it did not contain a reading. -/
    reportWithoutReading : Status
  | /-- A genuine sample was received (this includes `s = 0`). -/
    ok : Reading → Status

/--
Classify a record without collapsing the two missing reasons together.
-/
def statusOf : Record → Status
  | none => Status.noReport
  | some { sample := none } => Status.reportWithoutReading
  | some { sample := some s } => Status.ok s

/-- Why a flattened reading is missing. -/
inductive MissingReason where
  | /-- The outer layer was empty. -/
    noReport : MissingReason
  | /-- The outer layer was present but the inner reading was empty. -/
    reportWithoutReading : MissingReason

/--
The missing reason for a record whose flattened reading is `none`.

This is defined by case analysis on the record, not guessed from the final
flattened value, so the two distinct missing reasons stay separate even though
they produce the same `none`.
-/
def missingReason : (r : Record) → (h : flatten r = none) → MissingReason
  | none, _ => MissingReason.noReport
  | some { sample := none }, _ => MissingReason.reportWithoutReading
  | some { sample := some _ }, h => by contradiction

/-- A record that flattens to `none` is one of the two explicitly missing shapes. -/
inductive FlattenNone : Record → Prop where
  | /-- The outer layer was empty. -/
    noReport : FlattenNone none
  | /-- The outer layer held a report whose inner reading was empty. -/
    reportWithoutReading : FlattenNone (some { sample := none })

/-- `flatten r = none` holds exactly for the two explicitly missing shapes. -/
theorem flattenNone_iff (r : Record) : flatten r = none ↔ FlattenNone r := by
  cases r with
  | none => exact ⟨fun _ => FlattenNone.noReport, fun _ => rfl⟩
  | some rep =>
      cases rep with
      | mk sample =>
          cases sample with
          | none => exact ⟨fun _ => FlattenNone.reportWithoutReading, fun _ => rfl⟩
          | some _ => exact ⟨fun h => by contradiction, fun h => nomatch h⟩

/-- The outer layer is empty precisely in the "no report" case. -/
def isNoReport (r : Record) : Prop :=
  r = none

/-- A present outer layer with an empty inner layer is "report without reading". -/
def isReportWithoutReading (r : Record) : Prop :=
  r = some { sample := none }

/-
## Behaviour of the flattening
-/

/-- Flattening an empty outer layer gives no reading. -/
theorem flatten_none : flatten none = none :=
  rfl

/-- A present report with an empty inner reading still gives no reading. -/
theorem flatten_report_without_reading (r : Report) (h : r.sample = none) :
    flatten (some r) = none := by
  cases r with
  | mk sample =>
      cases sample with
      | none => rfl
      | some _ => contradiction

/-- A report carrying a sample yields that exact sample, including zero. -/
theorem flatten_some (r : Report) (s : Reading) (h : r.sample = some s) :
    flatten (some r) = some s := by
  cases r with
  | mk sample =>
      cases sample with
      | none => contradiction
      | some t =>
          injection h with eq
          rw [eq]
          rfl

/-- A genuine zero sample is retained as `some 0`, not collapsed to `none`. -/
theorem flatten_zero_is_some :
    flatten (some { sample := some 0 }) = some (0 : Reading) :=
  rfl

/-- `flatten` returns `some s` exactly when a report carried the sample `s`. -/
theorem flatten_some_iff (r : Record) (s : Reading) :
    flatten r = some s ↔
      ∃ (rep : Report), r = some rep ∧ rep.sample = some s := by
  cases r with
  | none => simp [flatten]
  | some rep =>
      cases rep with
      | mk sample =>
          cases sample with
          | none => simp [flatten]
          | some t =>
              simp only [flatten]
              constructor
              · intro eq
                injection eq with hts
                exact ⟨⟨some t⟩, rfl, by rw [hts]⟩
              · rintro ⟨w, heq, hs⟩
                injection heq with hrep
                rw [←hrep] at hs
                injection hs with hts
                rw [hts]

/-- `flatten` returns `none` for both missing shapes and never for a real sample. -/
theorem flatten_none_iff (r : Record) :
    flatten r = none ↔
      r = none ∨ r = some { sample := none } := by
  cases r with
  | none => simp [flatten]
  | some rep =>
      cases rep with
      | mk sample =>
          cases sample with
          | none => simp [flatten]
          | some _ => simp [flatten]

/-- The classified status agrees with the flattened reading for genuine samples. -/
theorem status_ok_iff_flatten_some (r : Record) (s : Reading) :
    statusOf r = Status.ok s ↔ flatten r = some s := by
  cases r with
  | none => simp [statusOf, flatten]
  | some rep =>
      cases rep with
      | mk sample =>
          cases sample with
          | none => simp [statusOf, flatten]
          | some t => simp [statusOf, flatten]

/-- A genuine zero sample has a fixed, unambiguous home: it is an `ok` sample. -/
theorem status_zero_is_ok :
    statusOf (some { sample := some 0 }) = Status.ok (0 : Reading) :=
  rfl

end Sensor
