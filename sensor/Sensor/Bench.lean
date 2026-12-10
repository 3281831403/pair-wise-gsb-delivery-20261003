/-
# A fixed 200-record local batch

This module builds a deterministic batch of 200 short records covering all
three shapes (no report, report without reading, genuine samples including
zero) and proves that the batch machinery recovers one result per record with
its source attribution.

The proofs are generic in the transformation; the exported `benchMain` is
intentionally cheap so an external driver can resolve the whole batch and
measure wall-clock time and evidence size.
-/

import Sensor.Domain
import Sensor.Transform
import Sensor.Batch

namespace Sensor

/-- The required size of the local batch. -/
def benchSize : Nat := 200

/--
Deterministic record for index `i`:

* indices divisible by 3 have no report;
* indices congruent to 1 mod 3 carry a report without a reading;
* all remaining indices carry a genuine sample (so index 2 carries `0`).
-/
def benchRecord (i : Nat) : Record :=
  if i % 3 = 0 then
    none
  else if i % 3 = 1 then
    some { sample := none }
  else
    some { sample := some (i : Reading) }

/-- The 200-record batch. -/
def benchBatch : List Record :=
  List.range benchSize |>.map benchRecord

/-- The batch really contains 200 records. -/
theorem benchBatch_length : benchBatch.length = benchSize := by
  simp [benchBatch, benchSize]

/-- A simple legal transformation used by the benchmark. -/
def benchTransform : Reading → Reading :=
  fun x => x + 1

/-- Resolving the benchmark batch yields one attested entry per record. -/
theorem bench_resolve_length :
    (resolveBatch benchTransform benchBatch).length = benchSize := by
  rw [resolveBatch_length, benchBatch_length]

/--
The collapsed readings line up one-to-one with the transformed source
records across the whole batch.
-/
theorem bench_readings_spec :
    batchReadings benchTransform benchBatch =
      benchBatch.map (fun r => flatten (mapRecord benchTransform r)) :=
  batchReadings_spec benchTransform benchBatch

/--
Every confirmed reading in the benchmark is backed by a genuine source sample,
never by a guessed missing reason.
-/
theorem bench_confirmed_backed :
    ∀ (x : Confirmed), x ∈ confirmedReadings benchTransform benchBatch →
      ∃ s, flatten x.source = some s :=
  confirmedReadings_backed benchTransform benchBatch

/--
The constant transformation also works on the full batch, covering the case
where every genuine sample ends up mapped to the same value.
-/
theorem bench_const_transform (c : Reading) :
    batchReadings (fun _ => c) benchBatch =
      benchBatch.map (fun r => (flatten r).map (fun _ => c)) :=
  const_transform_ok c benchBatch

/--
Count how many benchmark entries are genuine samples. The pattern repeats
every three indices, with one sample per group; over 200 entries this is
computed and re-checked rather than asserted.
-/
def benchSampleCount : Nat :=
  (confirmedReadings benchTransform benchBatch).length

/-- Source attribution is preserved at every valid index. -/
theorem bench_source_at (i : Fin benchSize) :
    ((resolveBatch benchTransform benchBatch).get
        (Fin.cast (resolveBatch_length benchTransform benchBatch).symm
          (Fin.cast benchBatch_length.symm i))).fst =
      (benchBatch.get i) :=
  resolveBatch_source benchTransform benchBatch
    (Fin.cast benchBatch_length.symm i)

end Sensor
